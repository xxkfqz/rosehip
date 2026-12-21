# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""tag_reader.py - reads tags and audio properties via TagLib (pytaglib)
and parses CUE sheets via pylibcue.

Dependencies:
    pip install pytaglib pylibcue
"""
from __future__ import annotations

import contextlib
import os
import re
import threading
from typing import Any, Dict, List, Optional, Union

from PySide6.QtCore import QCoreApplication

try:
    import chardet
except ImportError:  # pragma: no cover
    chardet = None

import pylibcue
import taglib

# Mutex that serializes TagLib operations (see _quiet_taglib_stderr).
_taglib_mutex = threading.Lock()


@contextlib.contextmanager
def _quiet_taglib_stderr():
    """Suppresses C-level output from TagLib (warnings about invalid UTF-8,
    unopenable files, etc.). Uses a global mutex so that concurrent calls
    are safe.
    """
    with _taglib_mutex:
        saved_fd = None
        devnull_fd = None
        try:
            saved_fd = os.dup(2)
            devnull_fd = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull_fd, 2)
        except OSError:
            if saved_fd is not None:
                try:
                    os.close(saved_fd)
                except OSError:
                    pass
            if devnull_fd is not None:
                try:
                    os.close(devnull_fd)
                except OSError:
                    pass
            yield
            return
        try:
            yield
        finally:
            try:
                os.dup2(saved_fd, 2)
            except OSError:
                pass
            try:
                os.close(saved_fd)
            except OSError:
                pass
            try:
                os.close(devnull_fd)
            except OSError:
                pass


class TagReader:
    """Reads metadata of audio files and CUE sheets, normalizing it to the
    `tracks` schema."""

    EXT_TO_CODEC = {
        ".mp3": "MP3",
        ".flac": "FLAC",
        ".ogg": "Vorbis",
        ".oga": "Vorbis",
        ".opus": "Opus",
        ".wv": "WavPack",
        ".wavpack": "WavPack",
        ".m4a": "AAC",
        ".mp4": "AAC",
        ".aac": "AAC",
        ".wma": "WMA",
        ".ape": "APE",
        ".mpc": "MPC",
        ".tta": "TTA",
        ".s3m": "S3M",
        ".mod": "MOD",
        ".xm": "XM",
        ".it": "IT",
    }
    AUDIO_EXTENSIONS = frozenset(EXT_TO_CODEC.keys()) | {".cue"}

    _fallback_cue_encoding: str = "utf-8"

    # ==================================================================
    # Public API
    # ==================================================================

    @classmethod
    def configure(cls, *, cue_fallback_encoding: str = "utf-8") -> None:
        """Applies settings that affect tag reading."""
        cls._fallback_cue_encoding = (
                (cue_fallback_encoding or "utf-8").strip() or "utf-8"
        )

    @classmethod
    def read_audio_file(cls, path: str) -> Dict[str, Any]:
        """Reads tags and audio properties of a single audio file via TagLib.

        The file is validated first; C-level warnings from TagLib are
        suppressed.
        """
        # Pre-validation: if the file is missing or empty, return the
        # fallback without calling TagLib.
        try:
            st = os.stat(path)
            if st.st_size == 0:
                return cls._fallback(path)
        except OSError:
            return cls._fallback(path)

        # Read inside the "quiet" context. Everything TagLib returns must
        # be fetched inside it - once stderr suppression is lifted, the
        # data is no longer accessible (f.close() is inside as well).
        try:
            with _quiet_taglib_stderr():
                f = taglib.File(path)
                tags: Dict[str, List[str]] = dict(f.tags or {})
                length_sec = getattr(f, "length", 0) or 0
                sample_rate = getattr(f, "sampleRate", 0) or 0
                bitrate = getattr(f, "bitrate", None)
                try:
                    props = f.audioProperties()
                except Exception:
                    pass
                try:
                    f.close()
                except Exception:
                    pass
        except Exception:
            return cls._fallback(path)

        title = cls._first(tags, "TITLE") or os.path.splitext(
            os.path.basename(path)
        )[0]
        artist = cls._first(tags, "ARTIST") or ""
        album = cls._first(tags, "ALBUM")
        album_artist = cls._first(tags, "ALBUMARTIST") or cls._first(
            tags, "ALBUM_ARTIST"
        )
        year = cls._parse_year(
            cls._first(tags, "DATE") or cls._first(tags, "YEAR")
        )
        genre = cls._first(tags, "GENRE")
        track_number = cls._parse_int(cls._first(tags, "TRACKNUMBER"))
        disc_number = cls._parse_int(cls._first(tags, "DISCNUMBER"))

        duration_ms = int(length_sec * 1000)
        codec = cls.detect_codec(path)

        metadata: Dict[str, Any] = {}
        known_keys = {
            "TITLE", "ARTIST", "ALBUM", "ALBUMARTIST", "ALBUM_ARTIST",
            "DATE", "YEAR", "GENRE", "TRACKNUMBER", "DISCNUMBER",
        }
        for key, values in tags.items():
            if key not in known_keys:
                metadata[key] = values

        composer = cls._first(tags, "COMPOSER")
        if composer:
            metadata["composer"] = composer
        bpm = cls._parse_int(cls._first(tags, "BPM"))
        if bpm:
            metadata["bpm"] = bpm
        encoder = cls._first(tags, "ENCODER")
        if encoder:
            metadata["encoder"] = encoder
        lyrics = cls._first(tags, "LYRICS") or cls._first(tags, "UNSYNCEDLYRICS")
        if lyrics:
            metadata["lyrics"] = lyrics

        return {
            "title": title,
            "artist": artist,
            "album": album,
            "album_artist": album_artist,
            "year": year,
            "track_number": track_number,
            "disc_number": disc_number,
            "genre": genre,
            "duration_ms": duration_ms,
            "codec": codec,
            "bitrate_kbps": bitrate,
            "sample_rate_hz": sample_rate,
            "metadata": metadata,
        }

    @classmethod
    def read_cue_file(cls, cue_path: str) -> List[Dict[str, Any]]:
        """Parses a CUE sheet: auto-detects the encoding, strips the BOM
        and converts MSF tuples to seconds.
        """
        raw = cls._read_cue_bytes(cue_path)
        if raw is None:
            return []

        text = cls._decode_cue_bytes(raw, cue_path)
        if text is None:
            return []

        # Parsing via a temporary file is more reliable than parse_str.
        cd = cls._parse_cue_text(text)
        if cd is None:
            return []

        # --- Audio file ---
        # First try to extract the FILE directive from the CUE text
        # (the most reliable approach).
        audio_filename = cls.peek_cue_audio_filename(text)

        # If the regex did not match, try the first track (some versions
        # of pylibcue expose a `filename` property on Track).
        if not audio_filename:
            tracks_list = list(cd)
            if tracks_list:
                audio_filename = getattr(tracks_list[0], "filename", None)
        if not audio_filename:
            return []

        audio_path = os.path.join(os.path.dirname(cue_path), audio_filename)

        # The file the CUE points to must exist; otherwise the CUE sheet
        # is broken and its tracks should not be imported.
        if not os.path.isfile(audio_path):
            return []

        audio_info = cls.read_audio_file(audio_path)
        total_duration_ms = audio_info["duration_ms"]

        # --- Album metadata ---
        album_title = cls._cdtext(cd, "title") or audio_info["album"]
        album_performer = cls._cdtext(cd, "performer") or audio_info["album_artist"]
        album_date = getattr(getattr(cd, "rem", None), "date", None)
        album_year = cls._parse_year(album_date) or audio_info["year"]

        # --- Tracks ---
        tracks = list(cd)
        result: List[Dict[str, Any]] = []

        for idx, tr in enumerate(tracks):
            start_msf = getattr(tr, "start", None)
            start_secs = cls._msf_to_seconds(start_msf)

            if idx + 1 < len(tracks):
                next_start_msf = getattr(tracks[idx + 1], "start", None)
                end_secs = cls._msf_to_seconds(next_start_msf)
            else:
                end_secs = total_duration_ms / 1000.0

            duration_ms = max(0, int((end_secs - start_secs) * 1000))

            track_number = getattr(tr, "track_number", None)
            if track_number is None:
                track_number = getattr(tr, "index", None)

            title = cls._cdtext(tr, "title") or QCoreApplication.translate(
                "TagReader", "Track %1"
            ).replace("%1", str(track_number))
            artist = cls._cdtext(tr, "performer") or album_performer

            metadata = audio_info["metadata"].copy()
            metadata["cue"] = {
                "cue_file_path": os.path.basename(cue_path),
                "audio_file_path": audio_path,
                "track_number": track_number,
                "start_secs": start_secs,
                "end_secs": end_secs,
            }

            result.append(
                {
                    "title": title,
                    "artist": artist,
                    "album": album_title,
                    "album_artist": album_performer,
                    "year": album_year,
                    "track_number": track_number,
                    "disc_number": audio_info["disc_number"],
                    "genre": audio_info["genre"],
                    "duration_ms": duration_ms,
                    "codec": audio_info["codec"],
                    "bitrate_kbps": audio_info["bitrate_kbps"],
                    "sample_rate_hz": audio_info["sample_rate_hz"],
                    "cue_start_secs": start_secs,
                    "metadata": metadata,
                }
            )

        return result

    @classmethod
    def peek_cue_audio_filename(cls, cue_path: str) -> Optional[str]:
        """Quickly extracts the FILE directive from a CUE file (for
        deduplication during file collection, without full pylibcue
        parsing).
        """
        raw = cls._read_cue_bytes(cue_path)
        if not raw:
            return None
        text = cls._decode_cue_bytes(raw, cue_path)
        if not text:
            return None

        # Strict variant with quotes.
        m = re.search(r'^FILE\s+"([^"]+)"', text, re.MULTILINE | re.IGNORECASE)
        if m:
            return m.group(1).strip()
        # Fallback for FILE without quotes.
        m = re.search(r'^FILE\s+(\S+)', text, re.MULTILINE | re.IGNORECASE)
        if m:
            return m.group(1).strip()
        return None

    @classmethod
    def get_cover_art(
            cls, file_path: str, max_size_kb: int = 1024
    ) -> Optional[tuple[str, bytes]]:
        """Returns (mime_type, data) of the cover art or None.

        max_size_kb > 0 - covers larger than this size are ignored.
        max_size_kb == 0 - the limit is disabled.

        Source priority:
          1) embedded cover in metadata (TagLib);
          2) cover.* / folder.* / front.* file next to the audio.
        """
        max_bytes = max_size_kb * 1024 if max_size_kb > 0 else None

        # 1. Embedded cover.
        try:
            with _quiet_taglib_stderr():
                f = taglib.File(file_path)
                pictures = getattr(f, "pictures", None)
                result = None
                if pictures:
                    pic = pictures[0]
                    data = getattr(pic, "data", None)
                    mime = getattr(pic, "mimeType", None) or "image/jpeg"
                    if data and (max_bytes is None or len(data) <= max_bytes):
                        result = (mime, bytes(data))
                try:
                    f.close()
                except Exception:
                    pass
                if result is not None:
                    return result
        except Exception:
            pass

        # 2. Cover file next to the audio.
        directory = os.path.dirname(file_path)
        base_names = ("cover", "Cover", "COVER",
                      "folder", "Folder", "front", "Front")
        exts = (".jpg", ".jpeg", ".png", ".webp")
        for base in base_names:
            for ext in exts:
                candidate = os.path.join(directory, base + ext)
                if not os.path.isfile(candidate):
                    continue
                try:
                    if max_bytes is not None and os.path.getsize(candidate) > max_bytes:
                        continue
                    with open(candidate, "rb") as cf:
                        data = cf.read()
                except OSError:
                    continue
                mime = (
                    "image/png" if ext == ".png"
                    else "image/webp" if ext == ".webp"
                    else "image/jpeg"
                )
                return (mime, data)
        return None

    @classmethod
    def detect_codec(cls, path: str) -> str:
        """Returns a human-readable codec name based on the file extension."""
        ext = os.path.splitext(path)[1].lower()
        return cls.EXT_TO_CODEC.get(ext, "UNKNOWN")

    # ==================================================================
    # CUE parsing internals
    # ==================================================================

    @classmethod
    def _detect_cue_encoding(cls, cue_path: str) -> Optional[str]:
        """Detects the encoding of a CUE file. Returns None if uncertain."""
        try:
            with open(cue_path, "rb") as f:
                raw = f.read(65536)
        except OSError:
            return None

        if not raw:
            return None

        # BOM is the most reliable indicator.
        if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
            return "utf-16"
        if raw.startswith(b"\xef\xbb\xbf"):
            return "utf-8-sig"

        if chardet is None:
            return None

        try:
            result = chardet.detect(raw)
        except Exception:
            return None

        encoding = result.get("encoding")
        confidence = result.get("confidence") or 0
        if encoding and confidence >= 0.7:
            return encoding
        return None

    @classmethod
    def _read_cue_bytes(cls, cue_path: str) -> Optional[bytes]:
        try:
            with open(cue_path, "rb") as f:
                return f.read()
        except OSError:
            return None

    @classmethod
    def _decode_cue_bytes(cls, raw: bytes, cue_path: str) -> Optional[str]:
        """Decodes raw CUE bytes by trying encoding candidates in order.

        Strips the BOM. Returns None if none of the encodings fit.
        """
        detected = cls._detect_cue_encoding(cue_path)

        candidates: list[str] = []
        if detected:
            candidates.append(detected)
        if cls._fallback_cue_encoding not in candidates:
            candidates.append(cls._fallback_cue_encoding)
        if "utf-8" not in candidates:
            candidates.append("utf-8")

        for enc in candidates:
            try:
                decoded = raw.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
            if decoded.startswith("\ufeff"):
                decoded = decoded[1:]
            return decoded
        return None

    @classmethod
    def _parse_cue_text(cls, text: str):
        """Parses CUE text via a temporary file (more reliable than
        parse_str)."""
        import tempfile

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                    mode="w",
                    suffix=".cue",
                    encoding="utf-8",
                    delete=False,
                    newline="\n",
            ) as tmp:
                tmp.write(text)
                tmp_path = tmp.name

            try:
                return pylibcue.parse_file(tmp_path, encoding="utf-8")
            except Exception:
                return None
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    @staticmethod
    def _msf_to_seconds(msf: Optional[tuple]) -> float:
        """(minutes, seconds, frames) → seconds."""
        if not msf:
            return 0.0
        minutes, seconds, frames = msf
        return minutes * 60.0 + seconds + frames / 75.0

    # ==================================================================
    # Tag parsing helpers
    # ==================================================================

    @staticmethod
    def _first(tags: Dict[str, List[str]], key: str) -> Optional[str]:
        values = tags.get(key)
        if values and isinstance(values, list):
            value = values[0]
            if isinstance(value, str):
                value = value.strip()
                if value == "-":
                    return None
                return value or None
            return value
        return None

    @staticmethod
    def _cdtext(obj: Any, field: str) -> Optional[str]:
        """Safely fetches a field from a pylibcue cdtext object.

        Returns None if the field is empty, missing, or equals '-' (pylibcue
        returns '-' for missing fields).
        """
        cdtext = getattr(obj, "cdtext", None)
        if cdtext is None:
            return None
        value = getattr(cdtext, field, None)
        if not value:
            return None
        if isinstance(value, str):
            value = value.strip()
            if value.startswith("\ufeff"):
                value = value[1:]
            if value == "-":
                return None
            return value or None
        return value

    @staticmethod
    def _parse_year(value: Optional[str]) -> Optional[int]:
        if not value:
            return None
        m = re.search(r"\d{4}", value)
        return int(m.group()) if m else None

    @staticmethod
    def _parse_int(value: Optional[str]) -> Optional[int]:
        if not value:
            return None
        m = re.search(r"\d+", value)
        return int(m.group()) if m else None

    # ==================================================================
    # Fallback
    # ==================================================================

    @classmethod
    def _fallback(cls, path: str) -> Dict[str, Any]:
        """Minimal track info used when TagLib cannot open the file."""
        return {
            "title": os.path.splitext(os.path.basename(path))[0],
            "artist": "",
            "album": None,
            "album_artist": None,
            "year": None,
            "track_number": None,
            "disc_number": None,
            "genre": None,
            "duration_ms": 0,
            "codec": cls.detect_codec(path),
            "bitrate_kbps": None,
            "sample_rate_hz": 0,
            "metadata": {},
        }


def get_tag_db_info(
        file_path: str,
) -> Union[Dict[str, Any], List[Dict[str, Any]]]:
    """Entry point for TrackDB.add_track.

    For .cue - a list of dicts (one per track).
    For other files - a single dict.
    """
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".cue":
        return TagReader.read_cue_file(file_path)
    return TagReader.read_audio_file(file_path)
