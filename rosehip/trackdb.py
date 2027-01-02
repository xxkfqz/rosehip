# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026-2027 xxkfqz

"""
trackdb.py - SQLite music library management with romanization.

Dependencies: sqlite3 (stdlib), romanizer (pip install romanizer).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from typing import Any, Dict, Iterable, List, Optional

from PySide6.QtCore import QCoreApplication

from rosehip.tag_reader import get_tag_db_info

try:
    from romanizer import romanize as _romanize_fn
except ImportError:  # pragma: no cover
    _romanize_fn = None

# Display label for tracks whose artist/album is missing.
# Translated once at import time; the translator is expected to be
# installed before this module is imported (standard main.py pattern).
UNKNOWN_LABEL = QCoreApplication.translate("TrackDB", "(not specified)")
# Internal marker stored in QTableWidgetItem UserRole. Not translatable.
UNKNOWN_SENTINEL = "\x00unknown"


# =========================================================================
# Romanization helpers
# =========================================================================

def needs_romanization(text: Optional[str]) -> bool:
    """Returns True if the text contains non-ASCII characters.

    Plain ASCII (Latin letters without diacritics, digits, basic
    punctuation) does not need romanization: FTS5 indexes the original
    columns as-is.
    """
    if not text:
        return False
    return any(ord(c) > 127 for c in text)


def _safe_romanize(text: Optional[str]) -> Optional[str]:
    """Returns the romanized string or None."""
    if not text or _romanize_fn is None:
        return None
    try:
        result = _romanize_fn(text)
    except Exception:
        return None

    if isinstance(result, (list, tuple)):
        result = " ".join(str(x) for x in result if x)
    if isinstance(result, str):
        result = result.strip()
        return result or None
    return None


def build_romanized_fields(tags: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """Builds {title, artist, album} with romanized versions.

    Fields that do not need romanization (pure ASCII) remain None -
    no row in tracks_romanized is created for them.
    """
    result: Dict[str, Optional[str]] = {}
    for field in ("title", "artist", "album"):
        value = tags.get(field)
        result[field] = (
            _safe_romanize(value) if needs_romanization(value) else None
        )
    return result


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS tracks (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path           TEXT NOT NULL,
    dir_path            TEXT NOT NULL DEFAULT '',
    cue_start_secs      REAL,
    file_size_bytes     INTEGER NOT NULL,
    file_mtime_ms       INTEGER NOT NULL,
    date_added_ms       INTEGER NOT NULL,
    date_scanned_ms     INTEGER NOT NULL,
    deleted_at_ms       INTEGER DEFAULT NULL,

    title               TEXT NOT NULL COLLATE NOCASE,
    artist              TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    album               TEXT COLLATE NOCASE,
    album_artist        TEXT COLLATE NOCASE,
    year                INTEGER,
    track_number        INTEGER,
    disc_number         INTEGER,
    genre               TEXT COLLATE NOCASE,
    duration_ms         INTEGER NOT NULL,

    codec               TEXT NOT NULL,
    bitrate_kbps        INTEGER,
    sample_rate_hz      INTEGER NOT NULL,

    play_count          INTEGER NOT NULL DEFAULT 0,
    rating              INTEGER CHECK (rating IS NULL OR rating BETWEEN 0 AND 100),

    metadata            TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata))
);

CREATE TABLE IF NOT EXISTS tracks_romanized (
    track_id            INTEGER PRIMARY KEY,
    title               TEXT COLLATE NOCASE,
    artist              TEXT COLLATE NOCASE,
    album               TEXT COLLATE NOCASE
);

CREATE TABLE IF NOT EXISTS playlists (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at_ms   INTEGER NOT NULL,
    updated_at_ms   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS playlist_tracks (
    playlist_id     INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    position        INTEGER NOT NULL,
    track_id        INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    PRIMARY KEY (playlist_id, position)
);

CREATE INDEX IF NOT EXISTS ix_playlist_tracks_track
    ON playlist_tracks(track_id);
CREATE INDEX IF NOT EXISTS ix_playlist_tracks_playlist
    ON playlist_tracks(playlist_id);

CREATE UNIQUE INDEX IF NOT EXISTS ux_tracks_file_cue
    ON tracks(file_path, COALESCE(cue_start_secs, -1));

CREATE INDEX IF NOT EXISTS ix_tracks_artist       ON tracks(artist)      WHERE deleted_at_ms IS NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_album        ON tracks(album)       WHERE deleted_at_ms IS NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_title        ON tracks(title)       WHERE deleted_at_ms IS NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_year         ON tracks(year DESC)   WHERE deleted_at_ms IS NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_genre        ON tracks(genre)       WHERE deleted_at_ms IS NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_codec        ON tracks(codec)       WHERE deleted_at_ms IS NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_play_count   ON tracks(play_count DESC)
                                                  WHERE deleted_at_ms IS NULL AND play_count > 0;
CREATE INDEX IF NOT EXISTS ix_tracks_rating       ON tracks(rating DESC)
                                                  WHERE deleted_at_ms IS NULL AND rating IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_date_added   ON tracks(date_added_ms DESC) WHERE deleted_at_ms IS NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_mtime        ON tracks(file_mtime_ms) WHERE deleted_at_ms IS NULL;
CREATE INDEX IF NOT EXISTS ix_tracks_sort
    ON tracks(year,
              album COLLATE NOCASE,
              dir_path,
              disc_number,
              track_number,
              title COLLATE NOCASE)
    WHERE deleted_at_ms IS NULL;

CREATE VIEW IF NOT EXISTS tracks_search_src AS
SELECT
    t.id,
    t.title,
    t.artist,
    COALESCE(t.album, '') AS album,
    COALESCE(t.genre, '') AS genre,
    COALESCE(json_extract(t.metadata, '$.lyrics'), '') AS lyrics,
    COALESCE(r.title, '')  AS title_romanized,
    COALESCE(r.artist, '') AS artist_romanized,
    COALESCE(r.album, '')  AS album_romanized
FROM tracks t
LEFT JOIN tracks_romanized r ON r.track_id = t.id;

CREATE VIRTUAL TABLE IF NOT EXISTS tracks_fts USING fts5(
    title, artist, album, genre, lyrics,
    title_romanized, artist_romanized, album_romanized,
    content='tracks_search_src',
    content_rowid='id',
    tokenize='unicode61 remove_diacritics 2',
    prefix='2 3'
);

CREATE TRIGGER IF NOT EXISTS tracks_ai AFTER INSERT ON tracks BEGIN
    INSERT INTO tracks_fts(
        rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    ) VALUES (
        new.id, new.title, new.artist, COALESCE(new.album, ''),
        COALESCE(new.genre, ''),
        COALESCE(json_extract(new.metadata, '$.lyrics'), ''),
        '', '', ''
    );
END;

CREATE TRIGGER IF NOT EXISTS tracks_au AFTER UPDATE ON tracks
WHEN OLD.title IS NOT NEW.title
  OR OLD.artist IS NOT NEW.artist
  OR COALESCE(OLD.album,'') IS NOT COALESCE(NEW.album,'')
  OR COALESCE(OLD.genre,'') IS NOT COALESCE(NEW.genre,'')
  OR COALESCE(json_extract(OLD.metadata, '$.lyrics'), '')
       IS NOT COALESCE(json_extract(NEW.metadata, '$.lyrics'), '')
BEGIN
    INSERT INTO tracks_fts(
        tracks_fts, rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT 'delete', old.id, old.title, old.artist, COALESCE(old.album, ''),
           COALESCE(old.genre, ''),
           COALESCE(json_extract(old.metadata, '$.lyrics'), ''),
           COALESCE((SELECT title  FROM tracks_romanized WHERE track_id = old.id), ''),
           COALESCE((SELECT artist FROM tracks_romanized WHERE track_id = old.id), ''),
           COALESCE((SELECT album  FROM tracks_romanized WHERE track_id = old.id), '');

    INSERT INTO tracks_fts(
        rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT new.id, new.title, new.artist, COALESCE(new.album, ''),
           COALESCE(new.genre, ''),
           COALESCE(json_extract(new.metadata, '$.lyrics'), ''),
           COALESCE((SELECT title  FROM tracks_romanized WHERE track_id = new.id), ''),
           COALESCE((SELECT artist FROM tracks_romanized WHERE track_id = new.id), ''),
           COALESCE((SELECT album  FROM tracks_romanized WHERE track_id = new.id), '');
END;

CREATE TRIGGER IF NOT EXISTS tracks_ad AFTER DELETE ON tracks BEGIN
    INSERT INTO tracks_fts(
        tracks_fts, rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT 'delete', old.id, old.title, old.artist, COALESCE(old.album, ''),
           COALESCE(old.genre, ''),
           COALESCE(json_extract(old.metadata, '$.lyrics'), ''),
           COALESCE((SELECT title  FROM tracks_romanized WHERE track_id = old.id), ''),
           COALESCE((SELECT artist FROM tracks_romanized WHERE track_id = old.id), ''),
           COALESCE((SELECT album  FROM tracks_romanized WHERE track_id = old.id), '');
END;

CREATE TRIGGER IF NOT EXISTS tracks_romanized_ai AFTER INSERT ON tracks_romanized BEGIN
    INSERT INTO tracks_fts(
        tracks_fts, rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT 'delete', t.id, t.title, t.artist, COALESCE(t.album, ''),
           COALESCE(t.genre, ''),
           COALESCE(json_extract(t.metadata, '$.lyrics'), ''),
           '', '', ''
    FROM tracks t WHERE t.id = new.track_id;

    INSERT INTO tracks_fts(
        rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT t.id, t.title, t.artist, COALESCE(t.album, ''),
           COALESCE(t.genre, ''),
           COALESCE(json_extract(t.metadata, '$.lyrics'), ''),
           COALESCE(new.title, ''), COALESCE(new.artist, ''), COALESCE(new.album, '')
    FROM tracks t WHERE t.id = new.track_id;
END;

CREATE TRIGGER IF NOT EXISTS tracks_romanized_au AFTER UPDATE ON tracks_romanized BEGIN
    INSERT INTO tracks_fts(
        tracks_fts, rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT 'delete', t.id, t.title, t.artist, COALESCE(t.album, ''),
           COALESCE(t.genre, ''),
           COALESCE(json_extract(t.metadata, '$.lyrics'), ''),
           COALESCE(old.title, ''), COALESCE(old.artist, ''), COALESCE(old.album, '')
    FROM tracks t WHERE t.id = new.track_id;

    INSERT INTO tracks_fts(
        rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT t.id, t.title, t.artist, COALESCE(t.album, ''),
           COALESCE(t.genre, ''),
           COALESCE(json_extract(t.metadata, '$.lyrics'), ''),
           COALESCE(new.title, ''), COALESCE(new.artist, ''), COALESCE(new.album, '')
    FROM tracks t WHERE t.id = new.track_id;
END;

CREATE TRIGGER IF NOT EXISTS tracks_romanized_ad AFTER DELETE ON tracks_romanized BEGIN
    INSERT INTO tracks_fts(
        tracks_fts, rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT 'delete', t.id, t.title, t.artist, COALESCE(t.album, ''),
           COALESCE(t.genre, ''),
           COALESCE(json_extract(t.metadata, '$.lyrics'), ''),
           COALESCE(old.title, ''), COALESCE(old.artist, ''), COALESCE(old.album, '')
    FROM tracks t WHERE t.id = old.track_id;

    INSERT INTO tracks_fts(
        rowid, title, artist, album, genre, lyrics,
        title_romanized, artist_romanized, album_romanized
    )
    SELECT t.id, t.title, t.artist, COALESCE(t.album, ''),
           COALESCE(t.genre, ''),
           COALESCE(json_extract(t.metadata, '$.lyrics'), ''),
           '', '', ''
    FROM tracks t WHERE t.id = old.track_id;
END;
"""

# Field filter regex:
#   %a: - artist, %A: - album, %y: - year,
#   %g: - genre,  %t: - title, %r: - rating, %f: - file path.
_FIELD_FILTER_RE = re.compile(
    r'%([aAgytrf]):(?:"([^"]*)"|(\S+))'
)


# ---------------------------------------------------------------------------
# TrackDB
# ---------------------------------------------------------------------------
class TrackDB:
    _FTS_OPS = {"AND", "OR", "NOT", "NEAR"}

    # ---------- Lifecycle ----------

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            PRAGMA journal_mode = WAL;
            PRAGMA foreign_keys = ON;
            PRAGMA synchronous = NORMAL;
            PRAGMA cache_size = -20000;
            PRAGMA temp_store = MEMORY;
            PRAGMA mmap_size = 268435456;
        """)
        self.conn.executescript(SCHEMA_SQL)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "TrackDB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------- Helpers ----------

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def _file_stats(path: str) -> tuple[int, int]:
        st = os.stat(path)
        return st.st_size, int(st.st_mtime * 1000)

    def _find_existing(self, file_path: str, cue_start: Optional[float]):
        if cue_start is None:
            return self.conn.execute(
                "SELECT id, file_mtime_ms FROM tracks "
                "WHERE file_path = ? AND cue_start_secs IS NULL",
                (file_path,),
            ).fetchone()
        return self.conn.execute(
            "SELECT id, file_mtime_ms FROM tracks "
            "WHERE file_path = ? AND cue_start_secs = ?",
            (file_path, cue_start),
        ).fetchone()

    # ---------- FTS tokenization ----------

    @staticmethod
    def _is_word_char(ch: str) -> bool:
        """A character that the FTS5 unicode61 tokenizer considers part
        of a token."""
        return ch.isalnum() or ch == "_"

    @classmethod
    def _tokenize_fts(cls, query: str) -> list[str]:
        """Splits a query into FTS-safe tokens.

        * Operators AND/OR/NOT (uppercase) are kept as-is.
        * Quoted fragments stay phrases (inside quotes the FTS5 parser
          does not choke on special characters).
        * Other tokens are split into alnum segments; each segment is
          wrapped as `"..."*` (phrase prefix) so unicode61 cannot trip.
        """
        if not query:
            return []

        tokens: list[str] = []
        i = 0
        n = len(query)

        while i < n:
            c = query[i]

            if c.isspace():
                i += 1
                continue

            if c == '"':
                # Quoted phrase
                j = i + 1
                while j < n and query[j] != '"':
                    j += 1
                phrase = query[i + 1:j]
                i = j + 1 if j < n else n

                # The phrase is useful only if it contains at least one
                # word character - otherwise it is empty after
                # tokenization and FTS5 would fail.
                if any(cls._is_word_char(ch) for ch in phrase):
                    # Problematic characters inside the phrase are left
                    # alone - unicode61 drops them, but the phrase stays
                    # valid. A trailing "*" turns the last token of the
                    # phrase into a prefix query.
                    tokens.append(f'"{phrase}"*')
                continue

            # Regular token - up to a space or a quote
            j = i
            while j < n and not query[j].isspace() and query[j] != '"':
                j += 1
            raw = query[i:j]
            i = j

            if raw in ("AND", "OR", "NOT", "NEAR"):
                tokens.append(raw)
                continue

            # Split into alnum segments: "rock-and-roll" → rock, and, roll
            segments: list[str] = []
            cur: list[str] = []
            for ch in raw:
                if cls._is_word_char(ch):
                    cur.append(ch)
                else:
                    if cur:
                        segments.append("".join(cur))
                        cur = []
            if cur:
                segments.append("".join(cur))

            for seg in segments:
                tokens.append(f'"{seg}"*')

        return tokens

    @classmethod
    def _to_prefix_query(cls, query: str) -> str:
        """Builds an FTS5 query from raw user input.

        Returns '' - safe, no search is performed.
        """
        return " ".join(cls._tokenize_fts(query or ""))

    @staticmethod
    def parse_field_filters(query: str) -> tuple[dict, str]:
        """Splits a query into field-prefix filters and a residual FTS
        query.

        Returns (filters, fts_query), where filters is a dict like
        {'artist': ..., 'album': ..., 'year': ..., 'genre': ...,
         'title': ..., 'rating': ..., 'file_path': ...}, and fts_query
        is the text without the `%x:...` fragments.

        Examples:
          %a:beatles                    → {'artist': 'beatles'}, ''
          %t:"call me" %a:90sflav       → {'title': 'call me',
                                           'artist': '90sflav'}, ''
          %y:1999                       → {'year': '1999'}, ''
          beatles %r:5                  → {'rating': '5'}, 'beatles'
        """
        if not query:
            return {}, ""

        filters: dict = {}
        for match in _FIELD_FILTER_RE.finditer(query):
            field_char = match.group(1)
            value = match.group(2) if match.group(2) is not None else match.group(3)
            if field_char == "a":
                filters["artist"] = value
            elif field_char == "A":
                filters["album"] = value
            elif field_char == "y":
                filters["year"] = value
            elif field_char == "g":
                filters["genre"] = value
            elif field_char == "t":
                filters["title"] = value
            elif field_char == "r":
                filters["rating"] = value
            elif field_char == "f":
                filters["file_path"] = value

        remaining = _FIELD_FILTER_RE.sub("", query).strip()

        # Remove INCOMPLETE prefixes: "%", "%a", "%a:", "%x:foo"
        # (the last one is an unknown field that the main regex does not
        # match).
        remaining = re.sub(r'%[a-zA-Z]*(?::\S*)?', '', remaining)

        # Just in case - lone "%" leftovers.
        remaining = remaining.replace("%", " ")
        remaining = re.sub(r"\s+", " ", remaining).strip()

        return filters, remaining

    # ---------- Row building ----------

    def _build_track_row(
            self,
            item: Dict[str, Any],
            file_path: str,
            size: int,
            mtime: int,
            now_ms: int,
    ) -> Dict[str, Any]:
        title = item.get("title") or os.path.splitext(os.path.basename(file_path))[0]
        artist = item.get("artist") or ""
        album = item.get("album")

        metadata = item.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}

        return {
            "file_path": file_path,
            "dir_path": os.path.dirname(file_path) or "",
            "cue_start_secs": item.get("cue_start_secs"),
            "file_size_bytes": size,
            "file_mtime_ms": mtime,
            "date_added_ms": now_ms,
            "date_scanned_ms": now_ms,
            "deleted_at_ms": None,
            "title": title,
            "artist": artist,
            "album": album,
            "album_artist": item.get("album_artist"),
            "year": item.get("year"),
            "track_number": item.get("track_number"),
            "disc_number": item.get("disc_number"),
            "genre": item.get("genre"),
            "duration_ms": int(item.get("duration_ms") or 0),
            "codec": item.get("codec") or "UNKNOWN",
            "bitrate_kbps": item.get("bitrate_kbps"),
            "sample_rate_hz": int(item.get("sample_rate_hz") or 0),
            "play_count": 0,
            "rating": None,
            "metadata": json.dumps(metadata, ensure_ascii=False),
        }

    def _upsert_romanized(self, track_id: int, tags: Dict[str, Any]) -> None:
        """Creates, updates, or deletes a romanization row.

        If none of the fields require romanization (pure ASCII), the row
        is not created in tracks_romanized.
        """
        rom = build_romanized_fields(tags)
        has_any = any(v is not None for v in rom.values())

        existing = self.conn.execute(
            "SELECT track_id FROM tracks_romanized WHERE track_id = ?",
            (track_id,),
        ).fetchone()

        if existing is None:
            if has_any:
                self.conn.execute(
                    "INSERT INTO tracks_romanized (track_id, title, artist, album) "
                    "VALUES (?, ?, ?, ?)",
                    (track_id, rom["title"], rom["artist"], rom["album"]),
                )
        else:
            if has_any:
                self.conn.execute(
                    "UPDATE tracks_romanized SET title=?, artist=?, album=? "
                    "WHERE track_id=?",
                    (rom["title"], rom["artist"], rom["album"], track_id),
                )
            else:
                self.conn.execute(
                    "DELETE FROM tracks_romanized WHERE track_id = ?",
                    (track_id,),
                )

    # ---------- Add / rescan ----------

    def add_track(self, file_path: str, *, force_rescan: bool = False) -> List[int]:
        info = get_tag_db_info(file_path)
        items: List[Dict[str, Any]] = info if isinstance(info, list) else [info]

        size, mtime = self._file_stats(file_path)
        now = self._now_ms()
        ids: List[int] = []

        with self.conn:
            for item in items:
                cue_start = item.get("cue_start_secs")
                existing = self._find_existing(file_path, cue_start)

                if (
                        existing is not None
                        and not force_rescan
                        and existing["file_mtime_ms"] == mtime
                ):
                    ids.append(existing["id"])
                    continue

                new_row = self._build_track_row(item, file_path, size, mtime, now)

                if existing is not None:
                    for user_field in ("date_added_ms", "play_count", "rating"):
                        new_row.pop(user_field, None)

                    set_sql = ", ".join(f"{k} = ?" for k in new_row)
                    self.conn.execute(
                        f"UPDATE tracks SET {set_sql}, deleted_at_ms = NULL WHERE id = ?",
                        list(new_row.values()) + [existing["id"]],
                    )
                    track_id = existing["id"]
                else:
                    cols = ", ".join(new_row.keys())
                    ph = ", ".join("?" * len(new_row))
                    cur = self.conn.execute(
                        f"INSERT INTO tracks ({cols}) VALUES ({ph})",
                        list(new_row.values()),
                    )
                    track_id = cur.lastrowid

                self._upsert_romanized(track_id, item)
                ids.append(track_id)

        return ids

    def add_tracks(self, file_paths: Iterable[str]) -> List[int]:
        all_ids: List[int] = []
        for path in file_paths:
            try:
                all_ids.extend(self.add_track(path))
            except FileNotFoundError:
                continue
        return all_ids

    # ---------- Lookups ----------

    def get_track(self, track_id: int):
        return self.conn.execute(
            "SELECT * FROM tracks WHERE id = ? AND deleted_at_ms IS NULL",
            (track_id,),
        ).fetchone()

    def find_by_path(self, file_path: str):
        return self.conn.execute(
            "SELECT * FROM tracks WHERE file_path = ? AND deleted_at_ms IS NULL",
            (file_path,),
        ).fetchall()

    # ---------- Deletion ----------

    def remove_track(self, track_id: int) -> bool:
        """Soft delete (sets deleted_at_ms)."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE tracks SET deleted_at_ms = ? "
                "WHERE id = ? AND deleted_at_ms IS NULL",
                (self._now_ms(), track_id),
            )
            return cur.rowcount > 0

    def remove_by_path(self, file_path: str) -> int:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE tracks SET deleted_at_ms = ? "
                "WHERE file_path = ? AND deleted_at_ms IS NULL",
                (self._now_ms(), file_path),
            )
            return cur.rowcount

    def hard_delete_track(self, track_id: int) -> bool:
        """Hard delete: romanization → track (order matters for FTS)."""
        with self.conn:
            self.conn.execute(
                "DELETE FROM tracks_romanized WHERE track_id = ?", (track_id,)
            )
            cur = self.conn.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
            return cur.rowcount > 0

    def purge_deleted(self) -> int:
        """Hard-deletes all soft-deleted rows."""
        with self.conn:
            rows = self.conn.execute(
                "SELECT id FROM tracks WHERE deleted_at_ms IS NOT NULL"
            ).fetchall()
            for r in rows:
                self.conn.execute(
                    "DELETE FROM tracks_romanized WHERE track_id = ?", (r["id"],)
                )
            cur = self.conn.execute(
                "DELETE FROM tracks WHERE deleted_at_ms IS NOT NULL"
            )
            return cur.rowcount

    # ---------- Search (FTS) ----------

    def search(self, query: str, limit: int = 50, offset: int = 0):
        query = query.strip()
        if not query:
            return []
        fts_query = self._to_prefix_query(query)
        return self.conn.execute(
            """
            SELECT t.*
            FROM tracks t
            JOIN tracks_fts ON tracks_fts.rowid = t.id
            WHERE tracks_fts MATCH ?
              AND t.deleted_at_ms IS NULL
            ORDER BY bm25(tracks_fts)
            LIMIT ? OFFSET ?
            """,
            (fts_query, limit, offset),
        ).fetchall()

    def search_full(self, query: str, limit: int = 200, offset: int = 0):
        return self.full_result(self.search(query, limit=limit, offset=offset))

    def search_tracks_with_filters(
            self,
            query: str,
            filters: dict,
            limit: int = -1,
            offset: int = 0,
    ):
        query = (query or "").strip()
        fts_query = self._to_prefix_query(query) if query else ""
        filters = filters or {}

        join = ""
        fts_clause = ""
        params: list = []

        # If fts_query is empty after tokenization, do not include MATCH.
        if fts_query:
            join = "JOIN tracks_fts ON tracks_fts.rowid = t.id"
            fts_clause = "AND tracks_fts MATCH ?"
            params.append(fts_query)

        where_parts: list[str] = []

        # --- artist (substring, case-insensitive via COLLATE NOCASE) ---
        if "artist" in filters:
            val = filters["artist"]
            if not val or val == UNKNOWN_LABEL:
                where_parts.append("TRIM(COALESCE(t.artist,'')) = ''")
            else:
                where_parts.append("t.artist LIKE ?")
                params.append(f"%{val}%")

        # --- album ---
        if "album" in filters:
            val = filters["album"]
            if not val or val == UNKNOWN_LABEL:
                where_parts.append("TRIM(COALESCE(t.album,'')) = ''")
            else:
                where_parts.append("t.album LIKE ?")
                params.append(f"%{val}%")

        # --- year (exact integer) ---
        if "year" in filters:
            try:
                y = int(filters["year"])
            except (ValueError, TypeError):
                return []
            where_parts.append("t.year = ?")
            params.append(y)

        # --- genre (substring - genre can be "Ambient; Electronic") ---
        if "genre" in filters:
            val = filters["genre"]
            where_parts.append("t.genre LIKE ?")
            params.append(f"%{val}%")

        # --- title (substring) ---
        if "title" in filters:
            val = filters["title"]
            where_parts.append("t.title LIKE ?")
            params.append(f"%{val}%")

        # --- file_path (substring) ---
        if "file_path" in filters:
            val = filters["file_path"]
            where_parts.append("t.file_path LIKE ?")
            params.append(f"%{val}%")

        # --- rating (0..5 stars → 0..100, step 20) ---
        if "rating" in filters:
            try:
                r = int(filters["rating"])
            except (ValueError, TypeError):
                return []
            if r == 0:
                where_parts.append("(t.rating IS NULL OR t.rating = 0)")
            elif 1 <= r <= 5:
                where_parts.append("t.rating = ?")
                params.append(r * 20)
            else:
                return []

        where_extra = (
            "AND " + " AND ".join(where_parts) if where_parts else ""
        )

        sql = f"""
            SELECT t.*
            FROM tracks t {join}
            WHERE t.deleted_at_ms IS NULL {fts_clause} {where_extra}
            ORDER BY t.year,
                     t.album COLLATE NOCASE,
                     t.dir_path,
                     t.disc_number,
                     t.track_number,
                     t.title COLLATE NOCASE
        """

        if limit > 0:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])

        return self.conn.execute(sql, params).fetchall()

    # ---------- Search (structured) ----------

    def search_by_artist(self, artist: str, limit: int = 100, offset: int = 0):
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE artist = ? AND deleted_at_ms IS NULL
            ORDER BY album, disc_number, track_number
            LIMIT ? OFFSET ?
            """,
            (artist, limit, offset),
        ).fetchall()

    def search_by_artist_full(self, artist: str, limit: int = 200, offset: int = 0):
        return self.full_result(
            self.search_by_artist(artist, limit=limit, offset=offset)
        )

    def search_by_album(self, album: str, limit: int = 100, offset: int = 0):
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE album = ? AND deleted_at_ms IS NULL
            ORDER BY disc_number, track_number
            LIMIT ? OFFSET ?
            """,
            (album, limit, offset),
        ).fetchall()

    def search_by_album_full(self, album: str, limit: int = 200, offset: int = 0):
        return self.full_result(
            self.search_by_album(album, limit=limit, offset=offset)
        )

    def search_by_genre(self, genre: str, limit: int = 100, offset: int = 0):
        pattern = f"%{genre}%"
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE genre LIKE ? AND deleted_at_ms IS NULL
            ORDER BY artist, album
            LIMIT ? OFFSET ?
            """,
            (pattern, limit, offset),
        ).fetchall()

    def search_by_genre_full(self, genre: str, limit: int = 200, offset: int = 0):
        return self.full_result(
            self.search_by_genre(genre, limit=limit, offset=offset)
        )

    def search_by_year(self, year: int, limit: int = 100, offset: int = 0):
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE year = ? AND deleted_at_ms IS NULL
            ORDER BY artist, album, disc_number, track_number
            LIMIT ? OFFSET ?
            """,
            (year, limit, offset),
        ).fetchall()

    def search_by_year_full(self, year: int, limit: int = 200, offset: int = 0):
        return self.full_result(
            self.search_by_year(year, limit=limit, offset=offset)
        )

    # ---------- User metrics ----------

    def increment_play_count(self, track_id: int, delta: int = 1) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE tracks SET play_count = play_count + ? WHERE id = ?",
                (delta, track_id),
            )

    def set_rating(self, track_id: int, rating: Optional[int]) -> None:
        if rating is not None and not (0 <= rating <= 100):
            raise ValueError(
                QCoreApplication.translate(
                    "TrackDB", "rating must be in 0..100 or None"
                )
            )
        with self.conn:
            self.conn.execute(
                "UPDATE tracks SET rating = ? WHERE id = ?",
                (rating, track_id),
            )

    def get_top_played(self, limit: int = 100):
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE play_count > 0 AND deleted_at_ms IS NULL
            ORDER BY play_count DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    def get_top_played_full(self, limit: int = 100):
        return self.full_result(self.get_top_played(limit=limit))

    def get_top_rated(self, limit: int = 100, min_rating: int = 1):
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE rating IS NOT NULL AND rating >= ? AND deleted_at_ms IS NULL
            ORDER BY rating DESC, artist, album
            LIMIT ?
            """,
            (min_rating, limit),
        ).fetchall()

    def get_top_rated_full(self, limit: int = 100, min_rating: int = 1):
        return self.full_result(
            self.get_top_rated(limit=limit, min_rating=min_rating)
        )

    def get_recently_added(self, limit: int = 100):
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE deleted_at_ms IS NULL
            ORDER BY date_added_ms DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    def get_recently_added_full(self, limit: int = 100):
        return self.full_result(self.get_recently_added(limit=limit))

    def get_most_played(self, limit: int = 100):
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE deleted_at_ms IS NULL
            ORDER BY play_count DESC, artist COLLATE NOCASE, title COLLATE NOCASE
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    def get_least_played(self, limit: int = 100):
        return self.conn.execute(
            """
            SELECT * FROM tracks
            WHERE deleted_at_ms IS NULL
            ORDER BY play_count ASC, artist COLLATE NOCASE, title COLLATE NOCASE
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    # ---------- Edit ----------

    def update_track(self, track_id: int, **fields) -> None:
        allowed = {
            "title", "artist", "album", "album_artist", "year", "track_number", "disc_number",
            "genre", "duration_ms", "codec", "bitrate_kbps", "sample_rate_hz", "metadata",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        if isinstance(updates.get("metadata"), dict):
            updates["metadata"] = json.dumps(updates["metadata"], ensure_ascii=False)

        with self.conn:
            set_sql = ", ".join(f"{k} = ?" for k in updates)
            self.conn.execute(
                f"UPDATE tracks SET {set_sql} WHERE id = ?",
                list(updates.values()) + [track_id],
            )

            # After UPDATE tracks - recompute the romanization row entirely.
            updated = self.conn.execute(
                "SELECT title, artist, album FROM tracks WHERE id = ?",
                (track_id,),
            ).fetchone()

            if updated is not None:
                rom_fields = build_romanized_fields(dict(updated))
                has_any = any(v is not None for v in rom_fields.values())

                existing = self.conn.execute(
                    "SELECT track_id FROM tracks_romanized WHERE track_id = ?",
                    (track_id,),
                ).fetchone()

                if has_any:
                    if existing:
                        self.conn.execute(
                            "UPDATE tracks_romanized SET title=?, artist=?, album=? "
                            "WHERE track_id=?",
                            (rom_fields["title"], rom_fields["artist"],
                             rom_fields["album"], track_id),
                        )
                    else:
                        self.conn.execute(
                            "INSERT INTO tracks_romanized (track_id, title, artist, album) "
                            "VALUES (?, ?, ?, ?)",
                            (track_id, rom_fields["title"], rom_fields["artist"],
                             rom_fields["album"]),
                        )
                elif existing:
                    self.conn.execute(
                        "DELETE FROM tracks_romanized WHERE track_id = ?",
                        (track_id,),
                    )

    # ---------- Aggregation (in-memory) ----------

    def aggregate_artists(self, tracks) -> List[Dict[str, Any]]:
        by_key: Dict[str, Dict[str, Any]] = {}
        for t in tracks:
            raw = (t["artist"] or "").strip()
            is_unknown = not raw
            key = UNKNOWN_SENTINEL if is_unknown else raw.lower()
            label = UNKNOWN_LABEL if is_unknown else raw

            rec = by_key.get(key)
            if rec is None:
                rec = {
                    "artist": label,
                    "track_count": 0,
                    "album_keys": set(),
                    "track_ids": [],
                    "is_unknown": is_unknown,
                }
                by_key[key] = rec
            rec["track_count"] += 1
            rec["track_ids"].append(t["id"])
            if t["album"]:
                aa = (t["album_artist"] or raw).lower()
                rec["album_keys"].add((t["album"].lower(), aa))

        def sort_key(item):
            _, rec = item
            return (0 if rec["is_unknown"] else 1, rec["artist"].lower())

        return [
            {
                "artist": rec["artist"],
                "track_count": rec["track_count"],
                "album_count": len(rec["album_keys"]),
                "track_ids": rec["track_ids"],
                "is_unknown": rec["is_unknown"],
            }
            for _, rec in sorted(by_key.items(), key=sort_key)
        ]

    def aggregate_albums(self, tracks) -> List[Dict[str, Any]]:
        by_key: Dict[tuple, Dict[str, Any]] = {}
        for t in tracks:
            album = (t["album"] or "").strip()
            if not album:
                key = (UNKNOWN_SENTINEL, "")
                is_unknown = True
                label = UNKNOWN_LABEL
                aa = ""
            else:
                aa = (t["album_artist"] or "").strip()
                key = (album.lower(), aa.lower())
                is_unknown = False
                label = album

            rec = by_key.get(key)
            if rec is None:
                rec = {
                    "album": label,
                    "album_artist": aa,
                    "year": t["year"],
                    "track_count": 0,
                    "track_ids": [],
                    "is_unknown": is_unknown,
                }
                by_key[key] = rec
            rec["track_count"] += 1
            rec["track_ids"].append(t["id"])
            if rec["year"] is None and t["year"]:
                rec["year"] = t["year"]

        def sort_key(item):
            _, rec = item
            return (
                0 if rec["is_unknown"] else 1,
                rec["album"].lower(),
                rec["album_artist"].lower(),
            )

        return [
            {
                "album": rec["album"],
                "album_artist": rec["album_artist"],
                "year": rec["year"],
                "track_count": rec["track_count"],
                "track_ids": rec["track_ids"],
                "is_unknown": rec["is_unknown"],
            }
            for _, rec in sorted(by_key.items(), key=sort_key)
        ]

    def full_result(self, tracks) -> Dict[str, list]:
        tracks_list = list(tracks)
        return {
            "tracks": tracks_list,
            "artists": self.aggregate_artists(tracks_list),
            "albums": self.aggregate_albums(tracks_list),
        }

    # ---------- Aggregation (full DB) ----------

    def aggregate_artists_full(self, query: str = "") -> List[Dict[str, Any]]:
        """Aggregates artists across the WHOLE database, optionally
        filtered by an FTS query. The "(not specified)" row always comes
        first if such tracks exist.
        """
        query = (query or "").strip()
        fts_query = self._to_prefix_query(query) if query else ""

        join = ""
        fts_clause = ""
        params: tuple = ()
        if query:
            join = "JOIN tracks_fts ON tracks_fts.rowid = t.id"
            fts_clause = "AND tracks_fts MATCH ?"
            params = (fts_query,)

        result: List[Dict[str, Any]] = []

        # "(not specified)"
        unknown_row = self.conn.execute(f"""
            SELECT COUNT(*) AS track_count
            FROM tracks t {join}
            WHERE t.deleted_at_ms IS NULL {fts_clause}
              AND TRIM(COALESCE(t.artist,'')) = ''
        """, params).fetchone()
        unknown_count = unknown_row["track_count"] if unknown_row else 0
        if unknown_count > 0:
            result.append({
                "artist": UNKNOWN_LABEL,
                "track_count": unknown_count,
                "album_count": 0,
                "is_unknown": True,
            })

        # Regular artists
        rows = self.conn.execute(f"""
            SELECT t.artist AS artist,
                   COUNT(*) AS track_count,
                   COUNT(DISTINCT CASE
                       WHEN TRIM(COALESCE(t.album,'')) != ''
                       THEN COALESCE(t.album,'') || char(0)
                            || COALESCE(t.album_artist, t.artist, '')
                       ELSE NULL
                   END) AS album_count
            FROM tracks t {join}
            WHERE t.deleted_at_ms IS NULL {fts_clause}
              AND TRIM(COALESCE(t.artist,'')) != ''
            GROUP BY t.artist COLLATE NOCASE
            ORDER BY t.artist COLLATE NOCASE
        """, params).fetchall()
        for row in rows:
            result.append({
                "artist": row["artist"],
                "track_count": row["track_count"],
                "album_count": row["album_count"],
                "is_unknown": False,
            })
        return result

    def aggregate_albums_full(
            self, query: str = "", artist_filters=None
    ) -> List[Dict[str, Any]]:
        """artist_filters: None | list of keys | single key.

        Each key is either an artist name (string), or UNKNOWN_LABEL /
        UNKNOWN_SENTINEL for "(not specified)"."""
        query = (query or "").strip()
        fts_query = self._to_prefix_query(query) if query else ""

        if artist_filters is None:
            artist_list: list = []
        elif isinstance(artist_filters, (list, tuple)):
            artist_list = list(artist_filters)
        else:
            artist_list = [artist_filters]

        has_unknown_artist = False
        known_artists: list[str] = []
        for af in artist_list:
            if af in (UNKNOWN_LABEL, UNKNOWN_SENTINEL):
                has_unknown_artist = True
            elif af:
                known_artists.append(af)

        join = ""
        fts_clause = ""
        params_list: list = []
        if query:
            join = "JOIN tracks_fts ON tracks_fts.rowid = t.id"
            fts_clause = "AND tracks_fts MATCH ?"
            params_list.append(fts_query)

        artist_parts: list[str] = []
        if has_unknown_artist:
            artist_parts.append("TRIM(COALESCE(t.artist,'')) = ''")
        if known_artists:
            placeholders = ", ".join("?" * len(known_artists))
            artist_parts.append(f"t.artist IN ({placeholders})")
            params_list.extend(known_artists)
        artist_clause = (
            "AND (" + " OR ".join(artist_parts) + ")" if artist_parts else ""
        )

        params = tuple(params_list)
        result: List[Dict[str, Any]] = []

        unknown_row = self.conn.execute(f"""
            SELECT COUNT(*) AS track_count
            FROM tracks t {join}
            WHERE t.deleted_at_ms IS NULL {fts_clause} {artist_clause}
              AND TRIM(COALESCE(t.album,'')) = ''
        """, params).fetchone()
        unknown_count = unknown_row["track_count"] if unknown_row else 0
        if unknown_count > 0:
            result.append({
                "album": UNKNOWN_LABEL,
                "album_artist": "",
                "year": None,
                "track_count": unknown_count,
                "is_unknown": True,
            })

        rows = self.conn.execute(f"""
            SELECT t.album AS album,
                   COALESCE(t.album_artist, '') AS album_artist,
                   MIN(t.year) AS year,
                   COUNT(*) AS track_count
            FROM tracks t {join}
            WHERE t.deleted_at_ms IS NULL {fts_clause} {artist_clause}
              AND TRIM(COALESCE(t.album,'')) != ''
            GROUP BY t.album COLLATE NOCASE,
                     COALESCE(t.album_artist, '') COLLATE NOCASE
            ORDER BY t.album COLLATE NOCASE,
                     COALESCE(t.album_artist, '') COLLATE NOCASE
        """, params).fetchall()
        for row in rows:
            result.append({
                "album": row["album"],
                "album_artist": row["album_artist"],
                "year": row["year"],
                "track_count": row["track_count"],
                "is_unknown": False,
            })
        return result

    def get_track_ids_for_artist(self, query: str, artist: str) -> List[int]:
        query = (query or "").strip()
        fts_query = self._to_prefix_query(query) if query else ""
        is_unknown = (
                artist == UNKNOWN_LABEL
                or artist == UNKNOWN_SENTINEL
                or not (artist or "").strip()
        )

        join = ""
        fts_clause = ""
        prefix: tuple = ()
        if query:
            join = "JOIN tracks_fts ON tracks_fts.rowid = t.id"
            fts_clause = "AND tracks_fts MATCH ?"
            prefix = (fts_query,)

        if is_unknown:
            sql = f"""
                SELECT t.id FROM tracks t {join}
                WHERE t.deleted_at_ms IS NULL {fts_clause}
                  AND TRIM(COALESCE(t.artist,'')) = ''
                ORDER BY t.album COLLATE NOCASE,
                     t.dir_path,
                     t.disc_number,
                     t.track_number,
                     t.title COLLATE NOCASE
            """
            params = prefix
        else:
            sql = f"""
                SELECT t.id FROM tracks t {join}
                WHERE t.deleted_at_ms IS NULL {fts_clause}
                  AND t.artist = ?
                ORDER BY t.album COLLATE NOCASE,
                     t.dir_path,
                     t.disc_number,
                     t.track_number,
                     t.title COLLATE NOCASE
            """
            params = prefix + (artist,)
        return [r[0] for r in self.conn.execute(sql, params).fetchall()]

    def get_track_ids_for_album(
            self, query: str, album: str, album_artist: str
    ) -> List[int]:
        query = (query or "").strip()
        fts_query = self._to_prefix_query(query) if query else ""
        is_unknown = (
                album == UNKNOWN_LABEL
                or album == UNKNOWN_SENTINEL
                or not (album or "").strip()
        )

        join = ""
        fts_clause = ""
        prefix: tuple = ()
        if query:
            join = "JOIN tracks_fts ON tracks_fts.rowid = t.id"
            fts_clause = "AND tracks_fts MATCH ?"
            prefix = (fts_query,)

        if is_unknown:
            sql = f"""
                SELECT t.id FROM tracks t {join}
                WHERE t.deleted_at_ms IS NULL {fts_clause}
                  AND TRIM(COALESCE(t.album,'')) = ''
                ORDER BY t.dir_path,
                     t.disc_number,
                     t.track_number,
                     t.title COLLATE NOCASE
            """
            params = prefix
        else:
            sql = f"""
                SELECT t.id FROM tracks t {join}
                WHERE t.deleted_at_ms IS NULL {fts_clause}
                  AND t.album = ?
                  AND COALESCE(t.album_artist, '') = ?
                ORDER BY t.dir_path,
                     t.disc_number,
                     t.track_number,
                     t.title COLLATE NOCASE
            """
            params = prefix + (album, album_artist)
        return [r[0] for r in self.conn.execute(sql, params).fetchall()]

    # ---------- Playlists ----------

    def create_playlist(self, name: str, track_ids: List[int]) -> int:
        """Creates or overwrites a playlist by name. Returns its id."""
        now = self._now_ms()
        name = name.strip()
        if not name:
            raise ValueError(
                QCoreApplication.translate("TrackDB", "playlist name is empty")
            )

        with self.conn:
            existing = self.conn.execute(
                "SELECT id FROM playlists WHERE name = ?", (name,)
            ).fetchone()

            if existing:
                playlist_id = existing["id"]
                self.conn.execute(
                    "UPDATE playlists SET updated_at_ms = ? WHERE id = ?",
                    (now, playlist_id),
                )
                self.conn.execute(
                    "DELETE FROM playlist_tracks WHERE playlist_id = ?",
                    (playlist_id,),
                )
            else:
                cur = self.conn.execute(
                    "INSERT INTO playlists (name, created_at_ms, updated_at_ms) "
                    "VALUES (?, ?, ?)",
                    (name, now, now),
                )
                playlist_id = cur.lastrowid

            seen: set[int] = set()
            position = 0
            for tid in track_ids:
                if tid in seen:
                    continue
                seen.add(tid)
                self.conn.execute(
                    "INSERT INTO playlist_tracks (playlist_id, position, track_id) "
                    "VALUES (?, ?, ?)",
                    (playlist_id, position, tid),
                )
                position += 1

            return playlist_id

    def append_to_playlist(self, playlist_id: int, track_ids: List[int]) -> int:
        """Appends tracks to an existing playlist, skipping duplicates.

        Returns the number of actually added tracks.
        """
        with self.conn:
            existing = self.conn.execute(
                "SELECT track_id FROM playlist_tracks WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchall()
            existing_ids = {r["track_id"] for r in existing}

            max_pos_row = self.conn.execute(
                "SELECT MAX(position) FROM playlist_tracks WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchone()
            max_pos = max_pos_row[0] if max_pos_row[0] is not None else -1

            added = 0
            for tid in track_ids:
                if tid in existing_ids:
                    continue
                existing_ids.add(tid)
                max_pos += 1
                self.conn.execute(
                    "INSERT INTO playlist_tracks (playlist_id, position, track_id) "
                    "VALUES (?, ?, ?)",
                    (playlist_id, max_pos, tid),
                )
                added += 1

            if added:
                self.conn.execute(
                    "UPDATE playlists SET updated_at_ms = ? WHERE id = ?",
                    (self._now_ms(), playlist_id),
                )
            return added

    def get_playlists(self):
        """Returns playlists with track counts."""
        return self.conn.execute(
            """
            SELECT p.id, p.name, p.created_at_ms, p.updated_at_ms,
                   COUNT(pt.track_id) AS track_count
            FROM playlists p
            LEFT JOIN playlist_tracks pt ON pt.playlist_id = p.id
            GROUP BY p.id
            ORDER BY p.name COLLATE NOCASE
            """
        ).fetchall()

    def get_playlist_tracks(self, playlist_id: int):
        """Returns tracks of a playlist in `position` order."""
        return self.conn.execute(
            """
            SELECT t.*
            FROM playlist_tracks pt
            JOIN tracks t ON t.id = pt.track_id
            WHERE pt.playlist_id = ? AND t.deleted_at_ms IS NULL
            ORDER BY pt.position
            """,
            (playlist_id,),
        ).fetchall()

    def delete_playlist(self, playlist_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM playlists WHERE id = ?", (playlist_id,)
            )
            return cur.rowcount > 0

    def rename_playlist(self, playlist_id: int, new_name: str) -> bool:
        new_name = new_name.strip()
        if not new_name:
            return False
        with self.conn:
            try:
                cur = self.conn.execute(
                    "UPDATE playlists SET name = ?, updated_at_ms = ? WHERE id = ?",
                    (new_name, self._now_ms(), playlist_id),
                )
                return cur.rowcount > 0
            except sqlite3.IntegrityError:
                return False

    # ---------- Maintenance ----------

    def rebuild_fts(self) -> None:
        with self.conn:
            self.conn.execute("INSERT INTO tracks_fts(tracks_fts) VALUES('rebuild')")

    def stats(self) -> Dict[str, Any]:
        row = self.conn.execute(
            """
            SELECT
                COUNT(*) AS total_rows,
                SUM(CASE WHEN deleted_at_ms IS NULL THEN 1 ELSE 0 END) AS active,
                SUM(CASE WHEN deleted_at_ms IS NOT NULL THEN 1 ELSE 0 END) AS soft_deleted,
                COALESCE(SUM(play_count), 0) AS total_plays
            FROM tracks
            """
        ).fetchone()
        rom_count = self.conn.execute(
            "SELECT COUNT(*) FROM tracks_romanized"
        ).fetchone()[0]
        result = dict(row)
        result["romanized_rows"] = rom_count
        return result
