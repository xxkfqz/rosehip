# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""search_worker.py - background track search against the database."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from rosehip.trackdb import TrackDB


class SearchWorker(QThread):
    """Runs an FTS + field-filter query in a separate thread.

    The worker opens its own `TrackDB` (a sqlite3.Connection is not
    thread-safe) and closes it when done. The result is reported via
    `finished_with_result(generation, rows)`; `generation` lets the main
    window drop stale results when the user types quickly.
    """

    finished_with_result = Signal(int, list)  # generation, rows

    def __init__(
        self,
        db_path: str,
        fts_query: str,
        filters: dict,
        generation: int,
        limit: int,
    ):
        super().__init__()
        self._db_path = db_path
        self._fts_query = fts_query
        # Snapshot the filters: the main thread may mutate its own copy
        # while the worker is running.
        self._filters = dict(filters)
        self._generation = generation
        self._limit = limit

    def run(self) -> None:
        rows: list = []
        db = None
        try:
            db = TrackDB(self._db_path)
            rows = db.search_tracks_with_filters(
                self._fts_query, self._filters, limit=self._limit,
            )
        except Exception:
            rows = []
        finally:
            if db is not None:
                db.close()

        # `rows` contains sqlite3.Row objects. They are safe to read from
        # another thread once the query has finished, and they are passed
        # to the main thread via a queued signal connection.
        self.finished_with_result.emit(self._generation, list(rows))
