# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""scan_worker.py - background audio file scanning.

Phase 1: recursive collection of files from directories (or accepting
         ready-made file paths).
         Progress is reported via the `collecting` signal.
Phase 2: scanning files (add_track).
         Progress is reported via the `progress` signal.
Cancellation is handled via QThread.requestInterruption().
"""
from __future__ import annotations

import os
import traceback

from PySide6.QtCore import QThread, Signal

from rosehip.tag_reader import TagReader
from rosehip.trackdb import TrackDB


class ScanWorker(QThread):
    """Scans files in a separate thread.

    The worker opens its own TrackDB inside `run()`, because
    sqlite3.Connection is not thread-safe.
    """

    collecting = Signal(int, int)  # dirs_processed, tracks_queued
    progress = Signal(int, int)  # processed, total
    finished_scan = Signal(int, int)  # added, failed
    cancelled = Signal()

    def __init__(self, db_path: str, paths: list[str]):
        super().__init__()
        self._db_path = db_path
        self._paths = paths

    def run(self) -> None:
        # ---------- Phase 1: file collection ----------
        audio_files: list[str] = []
        dirs_processed = 0

        for path in self._paths:
            if self.isInterruptionRequested():
                self.cancelled.emit()
                return

            if os.path.isdir(path):
                files, dirs_walked = self._walk_directory(path)
                audio_files.extend(files)
                dirs_processed += dirs_walked
                self.collecting.emit(dirs_processed, len(audio_files))
            elif os.path.isfile(path):
                ext = os.path.splitext(path)[1].lower()
                if ext in TagReader.AUDIO_EXTENSIONS:
                    audio_files.append(path)
                    self.collecting.emit(dirs_processed, len(audio_files))

        if self.isInterruptionRequested():
            self.cancelled.emit()
            return

        # ---------- Phase 2: file scanning ----------
        added = 0
        failed = 0
        total = len(audio_files)

        db = TrackDB(self._db_path)
        try:
            for i, path in enumerate(audio_files):
                if self.isInterruptionRequested():
                    self.cancelled.emit()
                    return
                try:
                    ids = db.add_track(path)
                    added += len(ids)
                except Exception:
                    failed += 1
                    print(f"Failed to add track {path}: {traceback.format_exc()}")
                self.progress.emit(i + 1, total)
        finally:
            db.close()

        self.finished_scan.emit(added, failed)

    def _walk_directory(self, root_dir: str) -> tuple[list[str], int]:
        """Recursively walks a directory. Returns (files, dirs_walked).

        CUE references are taken into account: audio files that are
        pointed to by CUE sheets are not included separately (otherwise
        the tracks would end up in the database twice).
        """
        cue_files: list[str] = []
        audio_files: list[str] = []
        dirs_walked = 0

        for dirpath, _, filenames in os.walk(root_dir):
            if self.isInterruptionRequested():
                return [], dirs_walked
            dirs_walked += 1

            for name in filenames:
                ext = os.path.splitext(name)[1].lower()
                full = os.path.join(dirpath, name)
                if ext == ".cue":
                    cue_files.append(full)
                elif ext in TagReader.AUDIO_EXTENSIONS:
                    audio_files.append(full)

            # Report collection progress by the number of directories
            # walked so far.
            self.collecting.emit(
                dirs_walked, len(cue_files) + len(audio_files),
            )

        # Deduplication: exclude audio files that are referenced by CUE sheets.
        referenced: set[str] = set()
        for cue in cue_files:
            audio_name = TagReader.peek_cue_audio_filename(cue)
            if audio_name:
                referenced.add(
                    os.path.normpath(
                        os.path.join(os.path.dirname(cue), audio_name),
                    ),
                )

        cue_bases = {
            os.path.normpath(os.path.splitext(c)[0]) for c in cue_files
        }

        result: list[str] = list(cue_files)
        for audio in audio_files:
            normalized = os.path.normpath(audio)
            if normalized in referenced:
                continue
            if os.path.splitext(normalized)[0] in cue_bases:
                continue
            result.append(audio)

        return result, dirs_walked
