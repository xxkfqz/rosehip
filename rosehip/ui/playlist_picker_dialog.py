# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""playlist_picker_dialog.py - dialog for picking a playlist to add tracks to."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtUiTools import loadUiType
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHeaderView,
    QInputDialog,
    QTableWidgetItem,
)

Ui_PlaylistPickerDialog, _UiBase = loadUiType("ui/PlaylistPickerDialog.ui")


class PlaylistPickerDialog(QDialog, Ui_PlaylistPickerDialog):
    """Dialog for selecting an existing playlist or creating a new one.

    Results after `accept()`:
      * selected_playlist_id() → int (an existing playlist was chosen)
      * new_playlist_name()    → str (the user created a new one)
    """

    # ==================================================================
    # Lifecycle / setup
    # ==================================================================

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.setupUi(self)

        self._db = db
        self._selected_playlist_id: int | None = None
        self._new_playlist_name: str | None = None

        h = self.playlistsTable.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.playlistsTable.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.playlistsTable.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.playlistsTable.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )

        self.searchEdit.textChanged.connect(self._refresh_table)
        self.playlistsTable.cellDoubleClicked.connect(self._on_row_double_clicked)
        self.newPlaylistBtn.clicked.connect(self._on_new_playlist)

        self._refresh_table()

    # ==================================================================
    # Table refresh
    # ==================================================================

    def _refresh_table(self) -> None:
        query = self.searchEdit.text().strip().lower()
        playlists = self._db.get_playlists()

        filtered = [
            p for p in playlists if not query or query in p["name"].lower()
        ]

        self.playlistsTable.setRowCount(0)
        self.playlistsTable.setRowCount(len(filtered))

        for row, p in enumerate(filtered):
            name_item = QTableWidgetItem(p["name"])
            name_item.setData(Qt.ItemDataRole.UserRole, p["id"])
            self.playlistsTable.setItem(row, 0, name_item)
            self.playlistsTable.setItem(
                row, 1, QTableWidgetItem(str(p["track_count"]))
            )

    # ==================================================================
    # Selection
    # ==================================================================

    def _on_row_double_clicked(self, row: int, column: int) -> None:
        item = self.playlistsTable.item(row, 0)
        if item is None:
            return
        self._selected_playlist_id = item.data(Qt.ItemDataRole.UserRole)
        self._new_playlist_name = None
        self.accept()

    def _on_new_playlist(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            self.tr("New playlist"),
            self.tr("Playlist name:"),
        )
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        self._new_playlist_name = name
        self._selected_playlist_id = None
        self.accept()

    # ==================================================================
    # API
    # ==================================================================

    def selected_playlist_id(self) -> int | None:
        return self._selected_playlist_id

    def new_playlist_name(self) -> str | None:
        return self._new_playlist_name
