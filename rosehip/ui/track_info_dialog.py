# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""track_info_dialog.py - window showing complete track information."""
from __future__ import annotations

import json

from PySide6.QtUiTools import loadUiType
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHeaderView,
    QTableWidgetItem,
)

from rosehip.trackdb import UNKNOWN_LABEL

Ui_TrackInfoDialog, _UiBase = loadUiType("ui/TrackInfoDialog.ui")


class TrackInfoDialog(QDialog, Ui_TrackInfoDialog):
    """Shows all track tags (database columns + metadata), the file path,
    and the duration.
    """

    # ==================================================================
    # Lifecycle
    # ==================================================================

    def __init__(self, track, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self._track = track

        h = self.tagsTable.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tagsTable.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.tagsTable.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )

        vh = self.tagsTable.verticalHeader()
        vh.setDefaultSectionSize(self.fontMetrics().height() + 2)
        vh.setMinimumSectionSize(1)

        self.filePathValue.setText(track["file_path"] or "")
        self.durationValue.setText(self._format_duration(track["duration_ms"]))

        self._fill_tags()

    # ==================================================================
    # Table population
    # ==================================================================

    def _fill_tags(self) -> None:
        track = self._track
        rows: list[tuple[str, str]] = []

        # 1. Main database columns.
        for key, label in self._column_labels():
            value = track[key] if key in track.keys() else None
            if value is None or value == "":
                continue
            if key == "cue_start_secs":
                text = f"{value:.2f}"
            else:
                text = str(value)
            rows.append((label, text))

        # Rating - shown separately, formatted.
        rating_text = self._format_rating(track["rating"])
        if rating_text:
            rows.append((self.tr("Rating"), rating_text))

        # 2. Metadata (JSON).
        try:
            metadata = json.loads(track["metadata"]) if track["metadata"] else {}
        except (json.JSONDecodeError, TypeError):
            metadata = {}

        if isinstance(metadata, dict):
            for key, value in metadata.items():
                if key == "lyrics" and value:
                    # The lyrics text can be long - show only its size.
                    rows.append((
                        self.tr("Lyrics"),
                        self.tr("(%1 chars)").replace(
                            "%1", str(len(str(value)))
                        ),
                    ))
                    continue
                formatted = self._format_metadata_value(value)
                if formatted:
                    rows.append((str(key), formatted))

        # 3. Populate the table.
        self.tagsTable.setRowCount(len(rows))
        for r, (name, value) in enumerate(rows):
            self.tagsTable.setItem(r, 0, QTableWidgetItem(name))
            self.tagsTable.setItem(r, 1, QTableWidgetItem(value))

    def _column_labels(self) -> list[tuple[str, str]]:
        """Column name → displayed label pairs.

        Built at call time (not at class-definition time) so that `self.tr`
        can use the currently installed translator.
        """
        return [
            ("title", self.tr("Title")),
            ("artist", self.tr("Artist")),
            ("album", self.tr("Album")),
            ("album_artist", self.tr("Album artist")),
            ("year", self.tr("Year")),
            ("track_number", self.tr("Track number")),
            ("disc_number", self.tr("Disc number")),
            ("genre", self.tr("Genre")),
            ("codec", self.tr("Codec")),
            ("bitrate_kbps", self.tr("Bitrate (kbps)")),
            ("sample_rate_hz", self.tr("Sample rate (Hz)")),
            ("play_count", self.tr("Play count")),
            ("cue_start_secs", self.tr("CUE start (s)")),
        ]

    # ==================================================================
    # Formatting helpers
    # ==================================================================

    @staticmethod
    def _format_duration(ms) -> str:
        if not ms:
            return ""
        total = ms // 1000
        h = total // 3600
        m = (total % 3600) // 60
        s = total % 60
        if h > 0:
            return f"{h}:{m:02d}:{s:02d}"
        return f"{m}:{s:02d}"

    @staticmethod
    def _format_rating(rating) -> str:
        if rating is None:
            return ""
        if rating == 0:
            return "0"
        return f"{rating // 20} ★ ({rating})"

    @staticmethod
    def _format_metadata_value(value) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value if len(value) <= 500 else value[:500] + "…"
        if isinstance(value, (int, float, bool)):
            return str(value)
        if isinstance(value, list):
            parts = [str(x) for x in value[:10]]
            text = ", ".join(parts)
            if len(value) > 10:
                text += f" … (+{len(value) - 10})"
            return text
        if isinstance(value, dict):
            try:
                text = json.dumps(value, ensure_ascii=False)
            except Exception:
                text = str(value)
            return text if len(text) <= 500 else text[:500] + "…"
        return str(value)
