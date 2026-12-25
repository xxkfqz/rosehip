# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""main_window.py - Rosehip main window."""
from __future__ import annotations

import base64
import os
import random
import re
import time
from collections import OrderedDict
from typing import Optional

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QItemSelectionModel,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtUiTools import loadUiType
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidgetItem,
)

from rosehip.audio_player import AudioPlayer, AudioPlayerError
from rosehip.scan_worker import ScanWorker
from rosehip.search_worker import SearchWorker
from rosehip.settings import Settings, load_settings, update_settings
from rosehip.tag_reader import TagReader
from rosehip.trackdb import TrackDB, UNKNOWN_LABEL, UNKNOWN_SENTINEL
from rosehip.ui.about_dialog import AboutDialog
from rosehip.ui.playlist_picker_dialog import PlaylistPickerDialog
from rosehip.ui.settings_dialog import SettingsDialog
from rosehip.ui.track_info_dialog import TrackInfoDialog

Ui_MainWindow, _UiBase = loadUiType("ui/MainWindow.ui")


class RosehipMainWindow(QMainWindow, Ui_MainWindow):
    PAGE_SIZE = 1000
    SEARCH_MAX_RESULTS = 10000
    SEARCH_CACHE_SIZE = 64

    # ==================================================================
    # Construction
    # ==================================================================

    def __init__(
            self,
            db_path: str | None = None,
            settings: Settings | None = None,
    ):
        super().__init__()
        self.setupUi(self)

        self.settings = (
            settings if settings is not None else load_settings()
        )
        TagReader.configure(
            cue_fallback_encoding=self.settings.cue_fallback_encoding,
        )

        if db_path is None:
            db_path = self.settings.db_path
        self.db = TrackDB(db_path)

        self.player = AudioPlayer()
        self.player.end_of_stream.connect(
            self._on_player_eof, Qt.ConnectionType.QueuedConnection
        )
        self.player.error_occurred.connect(
            self._on_player_error, Qt.ConnectionType.QueuedConnection
        )

        # --- Search / pagination ---
        self._current_query: str = ""
        self._current_filters: dict = {}
        self._current_fts_query: str = ""
        self._loaded_tracks: list = []
        self._loaded_offset: int = 0
        self._has_more: bool = False
        self._last_load_more_ts: float = 0.0

        # --- Search-result cache (LRU) ---
        self._search_cache: OrderedDict = OrderedDict()

        # --- Async search ---
        self._search_generation: int = 0
        self._search_workers: list[SearchWorker] = []

        # --- Filters (multi-select) ---
        self._selected_artists: list[str] = []
        # Each album key: (album, album_artist) | UNKNOWN_SENTINEL
        self._selected_albums: list = []

        # --- Playback ---
        self._current_track_id: int | None = None
        self._current_track_start_us: int = 0
        self._current_track_duration_us: int = 0
        self._current_track_max_pos_ms: int = 0

        # --- trackInfo ---
        self._track_info_timer = QTimer(self)
        self._track_info_timer.setInterval(4000)
        self._track_info_timer.timeout.connect(self._advance_track_info)
        self._track_info_track = None
        self._track_info_fields: list[tuple[str, str]] = []
        self._track_info_index = 0
        self._track_info_cover_data: Optional[tuple[str, str]] = None  # (mime, base64)

        # --- Playlist (sidebar) ---
        self._playlist_track_ids: list[int] = []
        self._playlist_tracks: dict[int, object] = {}
        self._playing_playlist_index: int | None = None
        self._playlist_query: str = ""

        # --- Playback modes ---
        self._repeat_mode: bool = False
        self._shuffle_mode: bool = False
        self._shuffle_played: set[int] = set()

        # --- Scanning ---
        self._scan_worker: ScanWorker | None = None
        self._scan_cancel_button: QPushButton | None = None

        # Flag set while tables are being repopulated; suppresses spurious
        # selectionChanged signals that fire during setRowCount(0)/setRowCount(N).
        self._refreshing: bool = False

        self._position_timer = QTimer(self)
        self._position_timer.setInterval(100)
        self._position_timer.timeout.connect(self._update_position)

        self._setup_headers()
        self._setup_selection()
        self._setup_connections()
        self._setup_shortcuts()

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self._setup_search_debounce()

        self._setup_search_debounce()
        self._restore_window_state()

        self._run_search(reset=True)
        self._refresh_playlist_table()
        self._refresh_playlists_table()

    # ==================================================================
    # Table setup
    # ==================================================================

    def _setup_headers(self) -> None:
        h = self.tracks.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)  # №
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)  # Title
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)  # Artist
        h.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)  # Album
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)  # Rating
        h.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)  # Year
        h.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)  # Length

        h = self.artists.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        h = self.albums.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        h = self.currentPlaylistTable.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.currentPlaylistTable.verticalHeader().setVisible(False)

        h = self.playlistsTable.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.playlistsTable.verticalHeader().setVisible(False)

    def _setup_selection(self) -> None:
        # Library tables: ExtendedSelection - Ctrl/Shift for multi-select.
        for table in (self.tracks, self.artists, self.albums):
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            table.setAlternatingRowColors(True)
            vh = table.verticalHeader()
            vh.setDefaultSectionSize(table.fontMetrics().height() + 2)
            vh.setMinimumSectionSize(1)

        # Sidebar and playlists list: single-select.
        for table in (self.currentPlaylistTable, self.playlistsTable):
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            table.setAlternatingRowColors(True)
            vh = table.verticalHeader()
            vh.setDefaultSectionSize(table.fontMetrics().height() + 2)
            vh.setMinimumSectionSize(1)

    def _setup_connections(self) -> None:
        self.actionOpen.triggered.connect(self._open_files)
        self.actionOpen_directory.triggered.connect(self._open_directory)
        self.actionPreferences.triggered.connect(self._on_preferences)
        self.actionExit.triggered.connect(self.close)
        self.actionSavePlaylist.triggered.connect(self._on_save_playlist)

        self.actionMostPlayed.triggered.connect(self._on_generate_most_played)
        self.actionLeastPlayed.triggered.connect(self._on_generate_least_played)
        self.actionAboutRosehip.triggered.connect(self._on_about_rosehip)
        self.actionAboutQt.triggered.connect(self._on_about_qt)

        # Library
        self.tracks.cellDoubleClicked.connect(self._on_track_double_clicked)
        self.tracks.cellClicked.connect(self._on_track_clicked)
        self.artists.itemDoubleClicked.connect(self._on_artist_double_clicked)
        self.albums.itemDoubleClicked.connect(self._on_album_double_clicked)
        self.artists.itemSelectionChanged.connect(self._on_artist_selection_changed)
        self.albums.itemSelectionChanged.connect(self._on_album_selection_changed)

        # Sidebar (playlist)
        self.currentPlaylistTable.cellDoubleClicked.connect(
            self._on_playlist_double_clicked
        )
        self.currentPlaylistSearch.textChanged.connect(
            self._on_playlist_search_changed
        )

        # Playlists tab
        self.playlistsTable.cellDoubleClicked.connect(
            self._on_playlist_row_double_clicked
        )

        # Playback controls
        self.playBtn.clicked.connect(self._on_play_clicked)
        self.pauseBtn.clicked.connect(self._on_pause_clicked)
        self.stopBtn.clicked.connect(self._on_stop_clicked)
        self.prevTrackBtn.clicked.connect(self._on_prev_clicked)
        self.nextTrackBtn.clicked.connect(self._on_next_clicked)
        self.trackSeekSlider.sliderReleased.connect(self._on_seek_released)

        # Playback modes
        self.repeatBtn.toggled.connect(self._on_repeat_toggled)
        self.shuffleBtn.toggled.connect(self._on_shuffle_toggled)

        # Context menus
        for table, handler in (
                (self.tracks, self._track_context_menu),
                (self.artists, self._artist_context_menu),
                (self.albums, self._album_context_menu),
                (self.currentPlaylistTable, self._playlist_context_menu),
                (self.playlistsTable, self._playlists_context_menu),
        ):
            table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            table.customContextMenuRequested.connect(handler)

    def _setup_search_debounce(self) -> None:
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(lambda: self._run_search(reset=True))
        self.trackSearch.textChanged.connect(lambda _: self._search_timer.start())

    # ==================================================================
    # Window state (geometry / splitters)
    # ==================================================================

    def _restore_window_state(self) -> None:
        if self.settings.window_geometry:
            try:
                geom = QByteArray.fromBase64(
                    self.settings.window_geometry.encode("ascii")
                )
                self.restoreGeometry(geom)
            except Exception:
                pass
        if self.settings.splitter_main_state:
            try:
                state = QByteArray.fromBase64(
                    self.settings.splitter_main_state.encode("ascii")
                )
                self.splitter.restoreState(state)
            except Exception:
                pass
        if self.settings.splitter_right_state:
            try:
                state = QByteArray.fromBase64(
                    self.settings.splitter_right_state.encode("ascii")
                )
                self.splitter_2.restoreState(state)
            except Exception:
                pass

    def _save_window_state(self) -> None:
        try:
            self.settings.window_geometry = bytes(
                self.saveGeometry().toBase64().data()
            ).decode("ascii")
            self.settings.window_is_maximized = self.isMaximized()
            self.settings.splitter_main_state = bytes(
                self.splitter.saveState().toBase64().data()
            ).decode("ascii")
            self.settings.splitter_right_state = bytes(
                self.splitter_2.saveState().toBase64().data()
            ).decode("ascii")
            update_settings(self.settings)
        except Exception:
            pass

    # ==================================================================
    # Keyboard
    # ==================================================================

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            # Escape inside a search field first unfocuses it (the text
            # stays in place). The next Escape clears artist/album filters.
            fw = QApplication.focusWidget()
            if fw is self.trackSearch or fw is self.currentPlaylistSearch:
                fw.clearFocus()
                event.accept()
                return
            if self._selected_artists or self._selected_albums:
                self._clear_filters()
                event.accept()
                return
        super().keyPressEvent(event)

    def _clear_filters(self) -> None:
        self._selected_artists = []
        self._selected_albums = []
        self._refreshing = True
        try:
            self.artists.clearSelection()
            self.albums.clearSelection()
        finally:
            self._refreshing = False
        self._run_search(reset=True, clear_filters=False)

    # ==================================================================
    # Keyboard shortcuts
    # ==================================================================

    def _setup_shortcuts(self) -> None:
        """Sets up shortcuts that don't have a matching menu action.

        Space / arrows are NOT handled here — QPushButton and QSlider
        accept ShortcutOverride for them, so a QShortcut wouldn't fire while
        they have focus. Those are handled in the app-wide `eventFilter`.
        """
        self._shortcut_focus_track_search = QShortcut(
            QKeySequence("Ctrl+F"), self
        )
        self._shortcut_focus_track_search.activated.connect(
            self._focus_track_search
        )

        self._shortcut_focus_playlist_search = QShortcut(
            QKeySequence("Ctrl+Shift+F"), self
        )
        self._shortcut_focus_playlist_search.activated.connect(
            self._focus_playlist_search
        )

        self._shortcut_playlists_tab = QShortcut(
            QKeySequence("Ctrl+P"), self
        )
        self._shortcut_playlists_tab.activated.connect(self._goto_playlists_tab)

    def _focus_track_search(self) -> None:
        """Moves focus to the tracks search field (Ctrl+F)."""
        self.mainTabWidget.setCurrentWidget(self.libraryTab)
        self.trackSearch.setFocus()
        self.trackSearch.selectAll()

    def _focus_playlist_search(self) -> None:
        """Moves focus to the sidebar playlist search field (Ctrl+Shift+F)."""
        self.currentPlaylistSearch.setFocus()
        self.currentPlaylistSearch.selectAll()

    def _goto_playlists_tab(self) -> None:
        """Switches to the Playlists tab (Ctrl+P)."""
        self.mainTabWidget.setCurrentWidget(self.playlistsTab)

    def _is_text_input_focused(self) -> bool:
        """True when a text-input widget has keyboard focus.

        Used to suppress Space/arrow handling while the user types in the
        search fields, spin boxes (their internal QLineEdit gets focus),
        or dropdowns.
        """
        fw = QApplication.focusWidget()
        return isinstance(fw, (QLineEdit, QComboBox))

    def _on_play_pause_shortcut(self) -> None:
        """Space — toggle play/pause."""
        if self._current_track_id is not None and self.player.is_playing():
            self._on_pause_clicked()
        else:
            self._on_play_clicked()

    def _seek_relative_us(self, delta_us: int) -> None:
        """Seek forward (positive delta) or backward (negative delta) by
        the given number of microseconds, clamped to the current track.
        """
        if self._current_track_id is None:
            return
        try:
            cur_us = self.player.get_position_us()
        except AudioPlayerError:
            return

        track_start_us = self._current_track_start_us
        track_end_us = track_start_us + self._current_track_duration_us
        new_abs_us = cur_us + delta_us
        new_abs_us = max(track_start_us, min(track_end_us, new_abs_us))

        try:
            self.player.seek(new_abs_us)
        except AudioPlayerError:
            return

    # ==================================================================
    # Menu actions
    # ==================================================================

    def _open_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            self.tr("Select audio files"),
            "",
            self.tr(
                "Audio files (*.mp3 *.flac *.ogg *.oga *.opus *.wv *.wavpack "
                "*.m4a *.mp4 *.aac *.wma *.ape *.mpc *.tta "
                "*.s3m *.mod *.xm *.it *.cue);;All files (*)"
            ),
        )
        if paths:
            self._scan_paths(paths)

    def _open_directory(self) -> None:
        """Multi-directory selection via a non-native Qt dialog."""
        dialog = QFileDialog(self, self.tr("Select directories to scan"))
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setOption(QFileDialog.Option.ShowDirsOnly, True)

        if not dialog.exec():
            return

        paths = dialog.selectedFiles()
        if not paths:
            return
        self._scan_paths(paths)

    def _on_preferences(self) -> None:
        old_page_size = self.settings.tracks_page_size

        dialog = SettingsDialog(self.settings, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self.settings = dialog.result_settings()
        update_settings(self.settings)

        if self.settings.tracks_page_size != old_page_size:
            # Apply the new page size immediately.
            self._run_search(reset=True)

        self.statusBar().showMessage(self.tr("Settings saved"), 2000)

    def _on_save_playlist(self) -> None:
        if not self._playlist_track_ids:
            QMessageBox.information(
                self,
                self.tr("Save playlist"),
                self.tr("The playlist is empty. Add tracks first."),
            )
            return

        name, ok = QInputDialog.getText(
            self, self.tr("Save playlist"), self.tr("Playlist name:"),
        )
        if not ok:
            return
        name = name.strip()
        if not name:
            return

        existing = self.db.conn.execute(
            "SELECT id FROM playlists WHERE name = ?", (name,)
        ).fetchone()
        if existing:
            reply = QMessageBox.question(
                self,
                self.tr("Overwrite playlist"),
                self._tr(
                    "Playlist “%1” already exists.\nOverwrite it?", name
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self.db.create_playlist(name, self._playlist_track_ids)
        self._refresh_playlists_table()
        self.statusBar().showMessage(
            self._tr(
                "Playlist “%1” saved (%2 tracks)",
                name, len(self._playlist_track_ids),
            ),
            3000,
        )

    def _on_generate_most_played(self) -> None:
        tracks = self.db.get_most_played(100)
        if not tracks:
            self.statusBar().showMessage(self.tr("Library is empty"), 2000)
            return

        from datetime import date
        name = self._tr("Most played on %1", date.today().isoformat())
        self.db.create_playlist(name, [t["id"] for t in tracks])
        self._refresh_playlists_table()
        self.statusBar().showMessage(
            self._tr("Saved playlist “%1”", name), 3000
        )

    def _on_generate_least_played(self) -> None:
        tracks = self.db.get_least_played(100)
        if not tracks:
            self.statusBar().showMessage(self.tr("Library is empty"), 2000)
            return

        from datetime import date
        name = self._tr("Least played on %1", date.today().isoformat())
        self.db.create_playlist(name, [t["id"] for t in tracks])
        self._refresh_playlists_table()
        self.statusBar().showMessage(
            self._tr("Saved playlist “%1”", name), 3000
        )

    def _on_about_rosehip(self) -> None:
        dialog = AboutDialog(self)
        dialog.exec()

    def _on_about_qt(self) -> None:
        QMessageBox.aboutQt(self)

    # ==================================================================
    # Scanning
    # ==================================================================

    def _scan_paths(self, paths: list[str]) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            QMessageBox.information(
                self,
                self.tr("Scanning"),
                self.tr("A scan is already in progress. Please wait."),
            )
            return

        # Cancel button in the status bar.
        self._scan_cancel_button = QPushButton(self.tr("Cancel"), self)
        self._scan_cancel_button.clicked.connect(self._cancel_scan)
        self.statusBar().addPermanentWidget(self._scan_cancel_button)

        self.statusBar().showMessage(self.tr("Searching for files…"))

        self._scan_worker = ScanWorker(self.db.db_path, paths)
        self._scan_worker.collecting.connect(self._on_scan_collecting)
        self._scan_worker.progress.connect(self._on_scan_progress)
        self._scan_worker.finished_scan.connect(self._on_scan_finished)
        self._scan_worker.cancelled.connect(self._on_scan_cancelled)
        self._scan_worker.start()

    def _cancel_scan(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.requestInterruption()
            self.statusBar().showMessage(self.tr("Cancelling scan…"))
            if self._scan_cancel_button is not None:
                self._scan_cancel_button.setEnabled(False)

    def _remove_scan_cancel_button(self) -> None:
        if self._scan_cancel_button is not None:
            self.statusBar().removeWidget(self._scan_cancel_button)
            self._scan_cancel_button.deleteLater()
            self._scan_cancel_button = None

    def _on_scan_collecting(self, dirs_processed: int, tracks_queued: int) -> None:
        self.statusBar().showMessage(
            self._tr(
                "Searching for files. %1 directories processed, "
                "%2 tracks queued",
                dirs_processed, tracks_queued,
            )
        )

    def _on_scan_progress(self, current: int, total: int) -> None:
        self.statusBar().showMessage(
            self._tr("Scanning: %1 / %2", current, total)
        )

    def _on_scan_finished(self, added: int, failed: int) -> None:
        self._remove_scan_cancel_button()
        if self._scan_worker is not None:
            self._scan_worker.wait(5000)
        self._scan_worker = None
        self.statusBar().showMessage(
            self._tr(
                "Scan complete: %1 tracks added, %2 failed.", added, failed
            ),
            5000,
        )
        self._invalidate_search_cache()
        self._run_search(reset=True)

    def _on_scan_cancelled(self) -> None:
        self._remove_scan_cancel_button()
        if self._scan_worker is not None:
            self._scan_worker.wait(5000)
        self._scan_worker = None
        self.statusBar().showMessage(self.tr("Scan cancelled"), 3000)
        self._invalidate_search_cache()
        # Pick up whatever tracks were added before cancellation.
        self._run_search(reset=True)

    # ==================================================================
    # Search / pagination
    # ==================================================================

    def _fetch_tracks(self, query: str, limit: int, offset: int):
        if query:
            return self.db.search(query, limit=limit, offset=offset)
        if limit < 0:
            return self.db.conn.execute(
                """
                SELECT * FROM tracks
                WHERE deleted_at_ms IS NULL
                ORDER BY year,
                         album COLLATE NOCASE,
                         disc_number,
                         track_number,
                         title COLLATE NOCASE
                """,
            ).fetchall()
        return self.db.conn.execute(
            """
            SELECT * FROM tracks
            WHERE deleted_at_ms IS NULL
            ORDER BY year,
                     album COLLATE NOCASE,
                     disc_number,
                     track_number,
                     title COLLATE NOCASE
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()

    def _has_effective_query(self) -> bool:
        """True if the search field contains something searchable: a valid
        FTS query or at least one field filter. Intermediate states like
        '%' or '%a' (unfinished prefixes) yield False - we then fall back
        to browse mode.
        """
        return bool(self._current_fts_query or self._current_filters)

    def _invalidate_search_cache(self) -> None:
        self._search_cache.clear()

    def _run_search(self, reset: bool = True, clear_filters: bool = True) -> None:
        if reset:
            self._current_query = self.trackSearch.text().strip()
            self._current_filters, self._current_fts_query = (
                TrackDB.parse_field_filters(self._current_query)
            )
            self._loaded_offset = 0
            self._loaded_tracks = []
            if clear_filters:
                self._selected_artists = []
                self._selected_albums = []

        if self._has_effective_query():
            if reset:
                # 1) Fast path - in-memory cache (dict lookup, microseconds).
                cached = self._get_cached_search()
                if cached is not None:
                    self._loaded_tracks = cached
                    self._has_more = False
                    self._refresh_tables()
                    return

                # 2) Slow path - background thread.
                self._start_search_worker()
            else:
                # "Load more" is not supported while a query is active.
                self._has_more = False
        else:
            # Browse mode (with or without an active filter): paginate.
            page_size = self.settings.tracks_page_size
            filters_active = bool(
                self._selected_artists or self._selected_albums
            )

            if page_size <= 0:
                if filters_active:
                    rows = self._query_filtered_tracks(limit=-1, offset=0)
                else:
                    rows = self._fetch_tracks("", -1, 0)
                has_more = False
            else:
                if filters_active:
                    rows = self._query_filtered_tracks(
                        limit=page_size + 1, offset=self._loaded_offset
                    )
                else:
                    rows = self._fetch_tracks(
                        "", page_size + 1, self._loaded_offset
                    )
                has_more = len(rows) > page_size
                if has_more:
                    rows = rows[:page_size]

            self._loaded_tracks.extend(rows)
            self._has_more = has_more
            self._loaded_offset += len(rows)
            self._refresh_tables()

    def _start_search_worker(self) -> None:
        """Starts a background search with a new generation number."""
        self._search_generation += 1
        gen = self._search_generation

        # No timeout - stays until the result arrives.
        self.statusBar().showMessage(self.tr("Searching…"), 0)

        worker = SearchWorker(
            self.db.db_path,
            self._current_fts_query,
            self._current_filters,
            gen,
            self.SEARCH_MAX_RESULTS + 1,
        )
        worker.finished_with_result.connect(
            self._on_search_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        self._search_workers.append(worker)
        worker.start()

    def _on_search_finished(self, generation: int, rows: list) -> None:
        """Slot for a worker result (invoked on the main thread)."""
        # Remove the finished worker from the list.
        worker = self.sender()
        if worker in self._search_workers:
            self._search_workers.remove(worker)
        try:
            worker.deleteLater()
        except Exception:
            pass

        # Stale result - ignore (the user has already typed a new query).
        if generation != self._search_generation:
            return

        truncated = len(rows) > self.SEARCH_MAX_RESULTS
        if truncated:
            rows = rows[: self.SEARCH_MAX_RESULTS]

        self._put_cached_search(rows, truncated)

        self._loaded_tracks = list(rows)
        self._has_more = False
        self._refresh_tables()

        if truncated:
            self.statusBar().showMessage(
                self._tr(
                    "Showing first %1 results. Refine your query.",
                    self.SEARCH_MAX_RESULTS,
                ),
                3000,
            )
        else:
            self.statusBar().clearMessage()

    def _get_cached_search(self) -> list | None:
        key = (
            self._current_fts_query,
            frozenset(self._current_filters.items()),
        )
        if key not in self._search_cache:
            return None
        rows, truncated = self._search_cache[key]
        self._search_cache.move_to_end(key)
        if truncated:
            self.statusBar().showMessage(
                self._tr(
                    "Showing first %1 results. Refine your query.",
                    self.SEARCH_MAX_RESULTS,
                ),
                3000,
            )
        return list(rows)

    def _put_cached_search(self, rows: list, truncated: bool) -> None:
        key = (
            self._current_fts_query,
            frozenset(self._current_filters.items()),
        )
        self._search_cache[key] = (rows, truncated)
        while len(self._search_cache) > self.SEARCH_CACHE_SIZE:
            self._search_cache.popitem(last=False)

    def _load_more(self) -> None:
        if not self._has_more:
            return
        now = time.monotonic()
        if now - self._last_load_more_ts < 0.5:
            return
        self._last_load_more_ts = now
        self._run_search(reset=False)

    # ==================================================================
    # Filtering (selection → visible subset)
    # ==================================================================

    @staticmethod
    def _filter_tracks_by_artists(tracks, artist_keys) -> list:
        if not artist_keys:
            return tracks
        has_unknown = UNKNOWN_SENTINEL in artist_keys
        known_lower = {a.lower() for a in artist_keys if a != UNKNOWN_SENTINEL}
        result = []
        for t in tracks:
            artist = (t["artist"] or "").strip()
            if not artist and has_unknown:
                result.append(t)
            elif artist and artist.lower() in known_lower:
                result.append(t)
        return result

    @staticmethod
    def _filter_tracks_by_albums(tracks, album_keys) -> list:
        if not album_keys:
            return tracks
        has_unknown = UNKNOWN_SENTINEL in album_keys
        known_lower = set()
        for k in album_keys:
            if k == UNKNOWN_SENTINEL:
                continue
            album_name, album_artist = k
            known_lower.add((album_name.lower(), album_artist.lower()))
        result = []
        for t in tracks:
            album = (t["album"] or "").strip()
            if not album:
                if has_unknown:
                    result.append(t)
                continue
            aa = ((t["album_artist"] or t["artist"]) or "").strip().lower()
            if (album.lower(), aa) in known_lower:
                result.append(t)
        return result

    def _filtered_tracks(self) -> list:
        """Returns the tracks to display.

        * FTS mode - filter `_loaded_tracks` in Python (the entire FTS result
          set is already in memory, up to SEARCH_MAX_RESULTS).
        * Browse mode - `_loaded_tracks` already contains the correct page
          (filtered or unfiltered, depending on the active filters).
        """
        if self._has_effective_query():
            tracks = self._loaded_tracks
            if self._selected_artists:
                tracks = self._filter_tracks_by_artists(
                    tracks, self._selected_artists
                )
            if self._selected_albums:
                tracks = self._filter_tracks_by_albums(
                    tracks, self._selected_albums
                )
            if self._selected_artists or self._selected_albums:
                tracks = self._sort_by_album_track(tracks)
            return tracks
        return self._loaded_tracks

    @staticmethod
    def _sort_by_album_track(tracks) -> list:
        """Sorts tracks for display: year → album → disc → track → title.

        Matches the SQL ORDER BY used in `_fetch_tracks` and
        `_query_filtered_tracks`. Tracks without a year sort first
        (SQLite NULL-first semantics).
        """
        return sorted(tracks, key=lambda t: (
            (t["year"] is not None, t["year"] or 0),
            (t["album"] or "").lower(),
            t["disc_number"] or 0,
            t["track_number"] or 0,
            (t["title"] or "").lower(),
        ))

    def _query_filtered_tracks(self, limit: int = -1, offset: int = 0) -> list:
        query = (self._current_query or "").strip()
        fts_query = self.db._to_prefix_query(query) if query else ""

        join = ""
        fts_clause = ""
        params: list = []
        if query:
            join = "JOIN tracks_fts ON tracks_fts.rowid = t.id"
            fts_clause = "AND tracks_fts MATCH ?"
            params.append(fts_query)

        # --- artists (OR) ---
        artist_parts: list[str] = []
        for key in self._selected_artists:
            if key == UNKNOWN_SENTINEL:
                artist_parts.append("TRIM(COALESCE(t.artist,'')) = ''")
            else:
                artist_parts.append("t.artist = ?")
                params.append(key)
        artist_clause = (
            "AND (" + " OR ".join(artist_parts) + ")" if artist_parts else ""
        )

        # --- albums (OR) ---
        album_parts: list[str] = []
        for key in self._selected_albums:
            if key == UNKNOWN_SENTINEL:
                album_parts.append("TRIM(COALESCE(t.album,'')) = ''")
            else:
                album_name, album_artist = key
                album_parts.append(
                    "(t.album = ? AND COALESCE(t.album_artist, t.artist, '') = ?)"
                )
                params.extend([album_name, album_artist])
        album_clause = (
            "AND (" + " OR ".join(album_parts) + ")" if album_parts else ""
        )

        sql = f"""
            SELECT t.*
            FROM tracks t {join}
            WHERE t.deleted_at_ms IS NULL {fts_clause} {artist_clause} {album_clause}
            ORDER BY t.year,
                     t.album COLLATE NOCASE,
                     t.disc_number,
                     t.track_number,
                     t.title COLLATE NOCASE
        """
        if limit > 0:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        return self.db.conn.execute(sql, params).fetchall()

    def _filtered_artists(self) -> list[dict]:
        """With an active query - aggregate from `_loaded_tracks`
        (build the tracks table first, then artists from it). Without a
        query - aggregate across the whole DB.
        """
        if self._has_effective_query():
            return self.db.aggregate_artists(self._loaded_tracks)
        return self.db.aggregate_artists_full("")

    def _filtered_albums(self) -> list[dict]:
        if self._has_effective_query():
            tracks = self._loaded_tracks
            if self._selected_artists:
                tracks = self._filter_tracks_by_artists(
                    tracks, self._selected_artists
                )
            return self.db.aggregate_albums(tracks)
        return self.db.aggregate_albums_full("", self._selected_artists)

    # ==================================================================
    # Library table population
    # ==================================================================

    def _refresh_tables(self) -> None:
        self._refresh_artists_table()
        self._refresh_albums_table()
        self._refresh_tracks_table()

    def _refresh_artists_table(self) -> None:
        self._refreshing = True
        try:
            artists = self._filtered_artists()
            self.artists.setRowCount(0)
            self.artists.setRowCount(len(artists))
            for row, a in enumerate(artists):
                item = QTableWidgetItem(a["artist"])
                if a.get("is_unknown"):
                    font = item.font()
                    font.setItalic(True)
                    item.setFont(font)
                    item.setData(Qt.ItemDataRole.UserRole, UNKNOWN_SENTINEL)
                else:
                    item.setData(Qt.ItemDataRole.UserRole, a["artist"])
                self.artists.setItem(row, 0, item)
                self.artists.setItem(
                    row, 1, QTableWidgetItem(str(a["album_count"]))
                )
                self.artists.setItem(
                    row, 2, QTableWidgetItem(str(a["track_count"]))
                )

            if self._selected_artists:
                selected_set = set(self._selected_artists)
                for row in range(self.artists.rowCount()):
                    it = self.artists.item(row, 0)
                    if it and it.data(Qt.ItemDataRole.UserRole) in selected_set:
                        index = self.artists.model().index(row, 0)
                        self.artists.selectionModel().select(
                            index,
                            QItemSelectionModel.SelectionFlag.Select
                            | QItemSelectionModel.SelectionFlag.Rows,
                        )
        finally:
            self._refreshing = False

    def _refresh_albums_table(self) -> None:
        self._refreshing = True
        try:
            albums = self._filtered_albums()
            self.albums.setRowCount(0)
            self.albums.setRowCount(len(albums))
            for row, al in enumerate(albums):
                item = QTableWidgetItem(al["album"])
                if al.get("is_unknown"):
                    font = item.font()
                    font.setItalic(True)
                    item.setFont(font)
                    item.setData(Qt.ItemDataRole.UserRole, UNKNOWN_SENTINEL)
                else:
                    item.setData(
                        Qt.ItemDataRole.UserRole,
                        (al["album"], al["album_artist"]),
                    )
                self.albums.setItem(row, 0, item)
                self.albums.setItem(
                    row, 1,
                    QTableWidgetItem(str(al["year"]) if al["year"] else ""),
                )
                self.albums.setItem(
                    row, 2, QTableWidgetItem(str(al["track_count"]))
                )

            if self._selected_albums:
                selected_set = set(self._selected_albums)
                for row in range(self.albums.rowCount()):
                    it = self.albums.item(row, 0)
                    if it and it.data(Qt.ItemDataRole.UserRole) in selected_set:
                        index = self.albums.model().index(row, 0)
                        self.albums.selectionModel().select(
                            index,
                            QItemSelectionModel.SelectionFlag.Select
                            | QItemSelectionModel.SelectionFlag.Rows,
                        )

        finally:
            self._refreshing = False

    def _refresh_tracks_table(self) -> None:
        self._refreshing = True
        try:
            filtered = self._filtered_tracks()
            self.tracks.clearSpans()
            self.tracks.setRowCount(0)

            # Pagination works uniformly now - show "load more" whenever
            # more rows are available (browse or browse+filter).
            show_load_more = self._has_more

            total_rows = len(filtered) + (1 if show_load_more else 0)
            self.tracks.setRowCount(total_rows)

            for row, t in enumerate(filtered):
                self._set_track_row(row, t)

            if show_load_more:
                row = len(filtered)
                item = QTableWidgetItem(self.tr("Load more results…"))
                item.setData(Qt.ItemDataRole.UserRole, -1)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                font = item.font()
                font.setItalic(True)
                item.setFont(font)
                self.tracks.setItem(row, 0, item)
                self.tracks.setSpan(row, 0, 1, self.tracks.columnCount())
        finally:
            self._refreshing = False

    def _set_track_row(self, row: int, t) -> None:
        num_item = QTableWidgetItem(
            str(t["track_number"]) if t["track_number"] else ""
        )
        num_item.setData(Qt.ItemDataRole.UserRole, t["id"])
        self.tracks.setItem(row, 0, num_item)

        title = (t["title"] or "").strip()
        self.tracks.setItem(
            row, 1,
            self._make_unknown_item() if not title else QTableWidgetItem(title),
        )
        artist = (t["artist"] or "").strip()
        self.tracks.setItem(
            row, 2,
            self._make_unknown_item() if not artist else QTableWidgetItem(artist),
        )
        album = (t["album"] or "").strip()
        self.tracks.setItem(
            row, 3,
            self._make_unknown_item() if not album else QTableWidgetItem(album),
        )

        # Rating: 20-100 → 1-5; 0 → "0"; None → ""
        rating = t["rating"]
        if rating is None:
            rating_text = ""
        elif rating == 0:
            rating_text = "0"
        else:
            rating_text = str(rating // 20)
        rating_item = QTableWidgetItem(rating_text)
        rating_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tracks.setItem(row, 4, rating_item)

        self.tracks.setItem(
            row, 5, QTableWidgetItem(str(t["year"]) if t["year"] else "")
        )
        self.tracks.setItem(
            row, 6, QTableWidgetItem(self._format_duration(t["duration_ms"]))
        )

    @staticmethod
    def _make_unknown_item() -> QTableWidgetItem:
        item = QTableWidgetItem(UNKNOWN_LABEL)
        font = item.font()
        font.setItalic(True)
        item.setFont(font)
        return item

    # ==================================================================
    # Formatting helpers
    # ==================================================================

    @staticmethod
    def _format_time(ms: int) -> str:
        total = max(0, ms) // 1000
        hours = total // 3600
        minutes = (total % 3600) // 60
        seconds = total % 60
        if hours > 0:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"

    @classmethod
    def _format_duration(cls, ms) -> str:
        if not ms:
            return ""
        return cls._format_time(ms)

    def _format_track_display(self, track) -> str:
        """Formats a track using the template from settings.

        Placeholders: %T (track number), %A (artist), %a (album),
        %y (year), %t (title). A single regex pass - the substituted
        values cannot be reinterpreted as placeholders.
        """
        fmt = self.settings.track_display_format or "%t"

        def repl(m):
            key = m.group(0)
            if key == "%T":
                return str(track["track_number"]) if track["track_number"] else ""
            if key == "%A":
                return track["artist"] or ""
            if key == "%a":
                return track["album"] or ""
            if key == "%y":
                return str(track["year"]) if track["year"] else ""
            if key == "%t":
                return track["title"] or ""
            return key

        result = re.sub(r"%[TAayt]", repl, fmt)
        result = re.sub(r"\s+", " ", result).strip(" -")
        return result or (track["title"] or "")

    def _format_track_info_fields(self, track) -> list[tuple[str, str]]:
        basename = os.path.basename(track["file_path"])
        base_no_ext = os.path.splitext(basename)[0]

        title = (track["title"] or "").strip()
        artist = (track["artist"] or "").strip()
        album = (track["album"] or "").strip()
        year = track["year"]
        length = self._format_duration(track["duration_ms"])

        title_is_fallback = (not title) or (title == base_no_ext)

        fields: list[tuple[str, str]] = []
        if not title_is_fallback:
            fields.append((self.tr("Track"), title))
        if artist:
            fields.append((self.tr("Artist"), artist))
        if year:
            fields.append((self.tr("Year"), str(year)))
        if length:
            fields.append((self.tr("Length"), length))
        if album:
            fields.append((self.tr("Album"), album))

        if not fields:
            fields.append((self.tr("File name"), basename))
        return fields

    # ==================================================================
    # trackInfo widget rendering
    # ==================================================================

    def _load_cover_b64(self, track) -> Optional[tuple[str, str]]:
        """Returns (mime, base64) of the cover art or None. Respects the
        `cover_max_size_kb` setting.
        """
        try:
            cover = TagReader.get_cover_art(
                track["file_path"],
                max_size_kb=self.settings.cover_max_size_kb,
            )
            if not cover:
                return None
            mime, data = cover
            b64 = base64.b64encode(data).decode("ascii")
            return (mime, b64)
        except Exception:
            return None

    def _render_cover_html(self) -> str:
        """Builds an <img> scaled to trackInfo's height."""
        if not self._track_info_cover_data:
            return ""
        mime, b64 = self._track_info_cover_data

        # Size - 1.5 of trackInfo's height, clamped to [48, 200].
        widget_height = self.trackInfo.height()
        if widget_height <= 0:
            target = 96  # before the first show
        else:
            target = max(48, min(200, widget_height // 1.5))

        return f'<img src="data:{mime};base64,{b64}" height="{target}" />'

    def _display_track_info(self, track) -> None:
        self._track_info_track = track
        self._track_info_fields = self._format_track_info_fields(track)
        self._track_info_index = 0
        self._track_info_cover_data = self._load_cover_b64(track)

        self._render_track_info_page()

        if len(self._track_info_fields) > 3:
            self._track_info_timer.start()
        else:
            self._track_info_timer.stop()

    def _render_track_info_page(self) -> None:
        fields = self._track_info_fields
        if not fields:
            self.trackInfo.setHtml("")
            return

        n = len(fields)
        if n <= 3:
            shown = fields
        else:
            idx = self._track_info_index % n
            shown = [fields[(idx + i) % n] for i in range(3)]

        text_html = "<br>".join(
            f"<b>{label}:</b> {value}" for label, value in shown
        )

        cover_html = self._render_cover_html()
        if cover_html:
            html = (
                '<table cellpadding="6" cellspacing="0"><tr>'
                f'<td valign="top">{cover_html}</td>'
                f'<td valign="top">{text_html}</td>'
                '</tr></table>'
            )
        else:
            html = text_html

        self.trackInfo.setHtml(html)

    def _advance_track_info(self) -> None:
        if len(self._track_info_fields) <= 3:
            return
        self._track_info_index = (
                                         self._track_info_index + 1
                                 ) % len(self._track_info_fields)
        self._render_track_info_page()

    # ==================================================================
    # Selection handlers (library filters)
    # ==================================================================

    def _on_artist_selection_changed(self) -> None:
        if self._refreshing:
            return
        new_artists: list[str] = []
        for it in self.artists.selectedItems():
            if it.column() == 0:
                v = it.data(Qt.ItemDataRole.UserRole)
                if v is not None:
                    new_artists.append(v)

        if set(new_artists) == set(self._selected_artists):
            return

        self._selected_artists = new_artists
        # The album context changed - reset the album selection.
        self._selected_albums = []
        self._run_search(reset=True, clear_filters=False)

    def _on_album_selection_changed(self) -> None:
        if self._refreshing:
            return
        new_albums: list = []
        for it in self.albums.selectedItems():
            if it.column() == 0:
                v = it.data(Qt.ItemDataRole.UserRole)
                if v is not None:
                    new_albums.append(v)

        if set(new_albums) == set(self._selected_albums):
            return

        self._selected_albums = new_albums
        self._run_search(reset=True, clear_filters=False)

    # ==================================================================
    # Track table clicks
    # ==================================================================

    def _on_track_clicked(self, row: int, column: int) -> None:
        item = self.tracks.item(row, 0)
        if item is None:
            return
        if item.data(Qt.ItemDataRole.UserRole) == -1:
            self._load_more()

    def _on_track_double_clicked(self, row: int, column: int) -> None:
        item = self.tracks.item(row, 0)
        if item is None:
            return
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if track_id == -1:
            self._load_more()
            return

        self._add_tracks_to_playlist([track_id], refresh=False)
        try:
            playlist_index = self._playlist_track_ids.index(track_id)
        except ValueError:
            self._refresh_playlist_table()
            return

        self._play_playlist_index(playlist_index)
        self._refresh_playlist_table()

    # ==================================================================
    # Sidebar (current playlist) management
    # ==================================================================

    def _add_tracks_to_playlist(
            self, track_ids: list[int], *, refresh: bool = True
    ) -> int:
        existing = set(self._playlist_track_ids)
        added = 0
        for tid in track_ids:
            if tid in existing:
                continue
            track = self.db.get_track(tid)
            if track is None:
                continue
            self._playlist_track_ids.append(tid)
            self._playlist_tracks[tid] = track
            existing.add(tid)
            added += 1
        if added and refresh:
            self._refresh_playlist_table()
        return added

    def _on_artist_double_clicked(self, item) -> None:
        artist_key = item.data(Qt.ItemDataRole.UserRole)
        if not artist_key:
            return
        track_ids = self._get_artist_track_ids(artist_key)
        display = (
            UNKNOWN_LABEL if artist_key == UNKNOWN_SENTINEL else artist_key
        )
        added = self._add_tracks_to_playlist(track_ids)
        if added:
            self.statusBar().showMessage(
                self._tr(
                    "Added %1 tracks by “%2” to playlist", added, display
                ),
                3000,
            )

    def _on_album_double_clicked(self, item) -> None:
        album_key = item.data(Qt.ItemDataRole.UserRole)
        if not album_key:
            return
        track_ids = self._get_album_track_ids(album_key)
        display = (
            UNKNOWN_LABEL if album_key == UNKNOWN_SENTINEL else album_key[0]
        )
        added = self._add_tracks_to_playlist(track_ids)
        if added:
            self.statusBar().showMessage(
                self._tr(
                    "Added %1 tracks from “%2” to playlist", added, display
                ),
                3000,
            )

    def _on_playlist_double_clicked(self, row: int, column: int) -> None:
        item = self.currentPlaylistTable.item(row, 0)
        if item is None:
            return
        tid = item.data(Qt.ItemDataRole.UserRole)
        if tid is None:
            return
        try:
            playlist_index = self._playlist_track_ids.index(tid)
        except ValueError:
            return
        if self._play_playlist_index(playlist_index):
            self._refresh_playlist_table()

    def _get_selected_playlist_index(self) -> int | None:
        rows = self.currentPlaylistTable.selectionModel().selectedRows()
        if not rows:
            return None
        row = rows[0].row()
        item = self.currentPlaylistTable.item(row, 0)
        if item is None:
            return None
        tid = item.data(Qt.ItemDataRole.UserRole)
        if tid is None:
            return None
        try:
            return self._playlist_track_ids.index(tid)
        except ValueError:
            return None

    def _on_playlist_search_changed(self, text: str) -> None:
        self._playlist_query = text
        self._refresh_playlist_table()

    def _refresh_playlist_table(self) -> None:
        self.currentPlaylistTable.setUpdatesEnabled(False)
        try:
            self.currentPlaylistTable.setRowCount(0)
            query = self._playlist_query.lower().strip()
            entries: list[tuple[int, int, object]] = []
            for i, tid in enumerate(self._playlist_track_ids):
                track = self._playlist_tracks.get(tid)
                if track is None:
                    continue
                if query:
                    haystack = " ".join([
                        track["title"] or "",
                        track["artist"] or "",
                        track["album"] or "",
                    ]).lower()
                    if query not in haystack:
                        continue
                entries.append((i, tid, track))
            self.currentPlaylistTable.setRowCount(len(entries))
            for row, (playlist_index, tid, track) in enumerate(entries):
                is_playing = playlist_index == self._playing_playlist_index
                num_item = QTableWidgetItem(str(playlist_index + 1))
                num_item.setData(Qt.ItemDataRole.UserRole, tid)
                if is_playing:
                    f = num_item.font()
                    f.setBold(True)
                    num_item.setFont(f)
                self.currentPlaylistTable.setItem(row, 0, num_item)
                title_item = QTableWidgetItem(self._format_track_display(track))
                if is_playing:
                    f = title_item.font()
                    f.setBold(True)
                    title_item.setFont(f)
                self.currentPlaylistTable.setItem(row, 1, title_item)
                length_item = QTableWidgetItem(
                    self._format_duration(track["duration_ms"])
                )
                if is_playing:
                    f = length_item.font()
                    f.setBold(True)
                    length_item.setFont(f)
                self.currentPlaylistTable.setItem(row, 2, length_item)
        finally:
            self.currentPlaylistTable.setUpdatesEnabled(True)

    def _clear_playlist(self) -> None:
        self._playlist_track_ids.clear()
        self._playlist_tracks.clear()
        self._playing_playlist_index = None
        self._shuffle_played.clear()
        self._refresh_playlist_table()

    def _remove_from_playlist(self, track_id: int) -> None:
        try:
            idx = self._playlist_track_ids.index(track_id)
        except ValueError:
            return
        if self._playing_playlist_index == idx:
            self._playing_playlist_index = None
        elif (self._playing_playlist_index is not None
              and self._playing_playlist_index > idx):
            self._playing_playlist_index -= 1
        self._playlist_track_ids.pop(idx)
        self._playlist_tracks.pop(track_id, None)
        # Shift indices in shuffle_played.
        self._shuffle_played = {
            (i if i < idx else i - 1)
            for i in self._shuffle_played if i != idx
        }
        self._refresh_playlist_table()

    # ==================================================================
    # Playlist navigation
    # ==================================================================

    def _get_next_playlist_index(self, current_index: int) -> int | None:
        n = len(self._playlist_track_ids)
        if n == 0:
            return None
        if self._shuffle_mode:
            available = [i for i in range(n) if i not in self._shuffle_played]
            if not available:
                if self._repeat_mode:
                    self._shuffle_played.clear()
                    available = list(range(n))
                else:
                    return None
            if not available:
                return None
            return random.choice(available)
        next_index = current_index + 1
        if next_index < n:
            return next_index
        if self._repeat_mode:
            return 0
        return None

    def _get_prev_playlist_index(self, current_index: int) -> int | None:
        n = len(self._playlist_track_ids)
        if n == 0:
            return None
        prev_index = current_index - 1
        if prev_index >= 0:
            return prev_index
        if self._repeat_mode:
            return n - 1
        return None

    def _play_playlist_index(self, index: int) -> bool:
        if not (0 <= index < len(self._playlist_track_ids)):
            return False
        tid = self._playlist_track_ids[index]
        if not self._play_track(tid):
            return False
        self._playing_playlist_index = index
        if self._shuffle_mode:
            self._shuffle_played.add(index)
        return True

    def _on_next_clicked(self) -> None:
        if not self._playlist_track_ids:
            return
        current = self._playing_playlist_index
        next_index = (
            0 if current is None else self._get_next_playlist_index(current)
        )
        if next_index is None:
            self.statusBar().showMessage(self.tr("End of playlist"), 2000)
            return
        if self._play_playlist_index(next_index):
            self._refresh_playlist_table()

    def _on_prev_clicked(self) -> None:
        if not self._playlist_track_ids:
            return
        current = self._playing_playlist_index
        if current is None:
            return
        prev_index = self._get_prev_playlist_index(current)
        if prev_index is None:
            try:
                self.player.seek(self._current_track_start_us)
            except AudioPlayerError:
                pass
            return
        if self._play_playlist_index(prev_index):
            self._refresh_playlist_table()

    def _on_repeat_toggled(self, checked: bool) -> None:
        self._repeat_mode = checked

    def _on_shuffle_toggled(self, checked: bool) -> None:
        self._shuffle_mode = checked
        if checked:
            if self._playing_playlist_index is not None:
                self._shuffle_played = {self._playing_playlist_index}
            else:
                self._shuffle_played = set()
        else:
            self._shuffle_played = set()

    # ==================================================================
    # Playback
    # ==================================================================

    def _resolve_audio_file(self, track) -> Optional[str]:
        """Returns the real audio file path for playback, or None if the
        file does not exist on disk.

        * Regular tracks — `file_path`.
        * CUE tracks — the audio file referenced by the CUE sheet: first
          from metadata (`audio_file_path`), then by parsing the CUE
          (FILE directive). The .cue file itself is NOT returned — it is
          not audio and cannot be played by FFmpeg.

        None is returned when no existing audio file could be found. The
        caller is expected to show a "file is missing" error.
        """
        if track["cue_start_secs"] is None:
            path = track["file_path"]
            return path if path and os.path.isfile(path) else None

        # CUE track — try the path stored in metadata first.
        import json as _json
        try:
            metadata = _json.loads(track["metadata"]) if track["metadata"] else {}
            cue_meta = metadata.get("cue") or {}
            audio_path = cue_meta.get("audio_file_path")
            if audio_path and os.path.isfile(audio_path):
                return audio_path
        except (_json.JSONDecodeError, TypeError, AttributeError):
            pass

        # Fallback: parse the CUE for its FILE directive.
        cue_path = track["file_path"]
        if (cue_path
                and cue_path.lower().endswith(".cue")
                and os.path.isfile(cue_path)):
            audio_name = TagReader.peek_cue_audio_filename(cue_path)
            if audio_name:
                audio_path = os.path.join(os.path.dirname(cue_path), audio_name)
                if os.path.isfile(audio_path):
                    return audio_path

        return None

    def _play_track(self, track_id: int) -> bool:
        # Finalize stats of the previous track first.
        self._finalize_current_track_stats()

        track = self._playlist_tracks.get(track_id)
        if track is None:
            track = self.db.get_track(track_id)
        if track is None:
            self.statusBar().showMessage(
                self._tr("Track %1 not found", track_id), 3000
            )
            return False

        audio_path = self._resolve_audio_file(track)
        if audio_path is None:
            self._show_missing_file_error(track)
            return False

        try:
            self.player.open(audio_path)
            cue_start = track["cue_start_secs"]
            if cue_start is not None:
                start_us = int(cue_start * 1_000_000)
                duration_us = int(track["duration_ms"] * 1000)
                self.player.play_segment(start_us, duration_us)
                self._current_track_start_us = start_us
            else:
                self.player.play()
                self._current_track_start_us = 0
        except AudioPlayerError as e:
            QMessageBox.warning(self, self.tr("Playback error"), str(e))
            return False

        self._current_track_id = track_id
        self._current_track_max_pos_ms = 0
        self._current_track_duration_us = int(track["duration_ms"] * 1000)

        duration_ms = max(1, int(track["duration_ms"]))
        self.trackSeekSlider.blockSignals(True)
        self.trackSeekSlider.setRange(0, duration_ms)
        self.trackSeekSlider.setValue(0)
        self.trackSeekSlider.blockSignals(False)

        self.trackTimer.setText(self._format_time(0))
        self._position_timer.start()

        self._display_track_info(track)
        return True

    def _on_play_clicked(self) -> None:
        if self._current_track_id is not None:
            try:
                self.player.play()
                self._position_timer.start()
                return
            except AudioPlayerError:
                pass
        playlist_index = self._get_selected_playlist_index()
        if playlist_index is None and self._playlist_track_ids:
            playlist_index = 0
        if playlist_index is not None:
            if self._play_playlist_index(playlist_index):
                self._refresh_playlist_table()

    def _on_pause_clicked(self) -> None:
        try:
            self.player.pause()
        except AudioPlayerError:
            pass

    def _on_stop_clicked(self) -> None:
        try:
            self.player.stop()
        except AudioPlayerError:
            pass

        self._finalize_current_track_stats()

        self._position_timer.stop()
        self.trackSeekSlider.blockSignals(True)
        self.trackSeekSlider.setRange(0, 1)
        self.trackSeekSlider.setValue(0)
        self.trackSeekSlider.blockSignals(False)
        self.trackTimer.setText(self._format_time(0))
        self._current_track_id = None
        self._playing_playlist_index = None
        self._current_track_start_us = 0
        self._current_track_duration_us = 0
        self._track_info_timer.stop()
        self._refresh_playlist_table()

    def _on_seek_released(self) -> None:
        if self._current_track_id is None:
            return
        rel_ms = self.trackSeekSlider.value()
        target_us = self._current_track_start_us + rel_ms * 1000
        try:
            self.player.seek(target_us)
        except AudioPlayerError:
            pass

    def _update_position(self) -> None:
        if self._current_track_id is None:
            return
        try:
            pos_us = self.player.get_position_us()
        except AudioPlayerError:
            return
        rel_pos_us = max(0, pos_us - self._current_track_start_us)
        pos_ms = rel_pos_us // 1000

        if pos_ms > self._current_track_max_pos_ms:
            self._current_track_max_pos_ms = pos_ms

        if not self.trackSeekSlider.isSliderDown():
            self.trackSeekSlider.blockSignals(True)
            self.trackSeekSlider.setValue(int(pos_ms))
            self.trackSeekSlider.blockSignals(False)
        self.trackTimer.setText(self._format_time(pos_ms))

    def _on_player_eof(self) -> None:
        self._position_timer.stop()
        self.trackSeekSlider.blockSignals(True)
        self.trackSeekSlider.setValue(0)
        self.trackSeekSlider.blockSignals(False)
        self.trackTimer.setText(self._format_time(0))

        self._finalize_current_track_stats()

        if self._playing_playlist_index is not None:
            next_index = self._get_next_playlist_index(
                self._playing_playlist_index
            )
            if next_index is not None:
                if self._play_playlist_index(next_index):
                    self._refresh_playlist_table()
                    return

        self.statusBar().showMessage(self.tr("Playback finished"), 3000)
        self._current_track_id = None
        self._playing_playlist_index = None
        self._current_track_start_us = 0
        self._current_track_duration_us = 0
        self._track_info_timer.stop()
        self._refresh_playlist_table()

    def _on_player_error(self, code: int) -> None:
        self._position_timer.stop()
        self._current_track_id = None
        self.statusBar().showMessage(
            self._tr("Playback error: %1", code), 5000
        )

    def _finalize_current_track_stats(self) -> None:
        """Increments play_count if at least 30 s or 50 % of the track was
        played. Resets _current_track_max_pos_ms to prevent double counting.
        """
        if self._current_track_id is None:
            return
        if self._current_track_max_pos_ms <= 0:
            return

        played_ms = self._current_track_max_pos_ms
        duration_ms = self._current_track_duration_us // 1000

        should_count = played_ms >= 30000
        if not should_count and duration_ms > 0:
            should_count = played_ms >= duration_ms // 2

        if should_count:
            self.db.increment_play_count(self._current_track_id)
            if self._current_track_id in self._playlist_tracks:
                updated = self.db.get_track(self._current_track_id)
                if updated is not None:
                    self._playlist_tracks[self._current_track_id] = updated

        self._current_track_max_pos_ms = 0

    # ==================================================================
    # Library navigation ("Go to artist" / "Go to album")
    # ==================================================================

    def _goto_artist(self, artist: str) -> None:
        """Resets the search and selects the given artist in the table."""
        if not artist:
            return

        # Clear the search without triggering the debounce timer.
        self.trackSearch.blockSignals(True)
        self.trackSearch.clear()
        self.trackSearch.blockSignals(False)

        self._current_query = ""
        self._run_search(reset=True)

        for row in range(self.artists.rowCount()):
            it = self.artists.item(row, 0)
            if it and it.data(Qt.ItemDataRole.UserRole) == artist:
                self.artists.selectRow(row)
                self.artists.scrollToItem(it)
                break

    def _goto_album(self, album: str, album_artist: str) -> None:
        if not album:
            return

        self.trackSearch.blockSignals(True)
        self.trackSearch.clear()
        self.trackSearch.blockSignals(False)

        self._current_query = ""
        self._run_search(reset=True)

        # Select the artist so that the albums table is filtered.
        if album_artist:
            for row in range(self.artists.rowCount()):
                it = self.artists.item(row, 0)
                if it and it.data(Qt.ItemDataRole.UserRole) == album_artist:
                    self.artists.selectRow(row)
                    break

        # Now find the target album.
        for row in range(self.albums.rowCount()):
            it = self.albums.item(row, 0)
            if it is None:
                continue
            key = it.data(Qt.ItemDataRole.UserRole)
            if isinstance(key, tuple) and len(key) == 2:
                if key[0] == album and key[1] == album_artist:
                    self.albums.selectRow(row)
                    self.albums.scrollToItem(it)
                    break

    def _open_directory_for_track(self, track) -> None:
        """Opens the file's directory in the system file manager."""
        audio_path = self._resolve_audio_file(track)
        if audio_path:
            directory = os.path.dirname(audio_path)
        else:
            directory = os.path.dirname(track["file_path"])

        if not directory or not os.path.isdir(directory):
            self.statusBar().showMessage(
                self.tr("Directory not found"), 3000
            )
            return

        QDesktopServices.openUrl(QUrl.fromLocalFile(directory))

    # ==================================================================
    # Playback helpers (context-menu actions)
    # ==================================================================

    def _play_track_by_id(self, track_id: int) -> None:
        """Ensures the track is in the playlist and starts playback."""
        if track_id not in self._playlist_tracks:
            self._add_tracks_to_playlist([track_id], refresh=False)
        try:
            idx = self._playlist_track_ids.index(track_id)
        except ValueError:
            self._refresh_playlist_table()
            return
        self._play_playlist_index(idx)
        self._refresh_playlist_table()

    def _play_tracks_from_start(self, track_ids: list[int]) -> None:
        """Adds tracks to the sidebar and starts with the first one."""
        if not track_ids:
            return
        self._add_tracks_to_playlist(track_ids, refresh=False)
        self._play_track_by_id(track_ids[0])

    def _get_artist_track_ids(self, artist_key) -> list[int]:
        if self._has_effective_query():
            filtered = self._filter_tracks_by_artists(
                self._loaded_tracks, [artist_key]
            )
            return [t["id"] for t in self._sort_by_album_track(filtered)]
        if artist_key == UNKNOWN_SENTINEL:
            return self.db.get_track_ids_for_artist("", UNKNOWN_LABEL)
        return self.db.get_track_ids_for_artist("", artist_key)

    def _get_album_track_ids(self, album_key) -> list[int]:
        if self._has_effective_query():
            filtered = self._filter_tracks_by_albums(
                self._loaded_tracks, [album_key]
            )
            return [t["id"] for t in self._sort_by_album_track(filtered)]
        if album_key == UNKNOWN_SENTINEL:
            return self.db.get_track_ids_for_album("", UNKNOWN_LABEL, "")
        album, album_artist = album_key
        return self.db.get_track_ids_for_album("", album, album_artist)

    def _get_artists_track_ids(self, artist_keys: list) -> list[int]:
        """Combined id list for a group of artists (deduplicated)."""
        seen: set[int] = set()
        result: list[int] = []
        for key in artist_keys:
            for tid in self._get_artist_track_ids(key):
                if tid not in seen:
                    seen.add(tid)
                    result.append(tid)
        return result

    def _get_albums_track_ids(self, album_keys: list) -> list[int]:
        seen: set[int] = set()
        result: list[int] = []
        for key in album_keys:
            for tid in self._get_album_track_ids(key):
                if tid not in seen:
                    seen.add(tid)
                    result.append(tid)
        return result

    def _play_artists(self, artist_keys: list) -> None:
        self._play_tracks_from_start(self._get_artists_track_ids(artist_keys))

    def _play_albums(self, album_keys: list) -> None:
        self._play_tracks_from_start(self._get_albums_track_ids(album_keys))

    def _add_artists_to_current_playlist(self, artist_keys: list) -> None:
        added = self._add_tracks_to_playlist(
            self._get_artists_track_ids(artist_keys)
        )
        if added:
            self.statusBar().showMessage(
                self._tr("Added %1 tracks to playlist", added), 3000
            )

    def _add_albums_to_current_playlist(self, album_keys: list) -> None:
        added = self._add_tracks_to_playlist(
            self._get_albums_track_ids(album_keys)
        )
        if added:
            self.statusBar().showMessage(
                self._tr("Added %1 tracks to playlist", added), 3000
            )

    def _add_tracks_to_current_playlist(self, track_id: int) -> None:
        """Adds a single track to the sidebar without starting playback."""
        added = self._add_tracks_to_playlist([track_id])
        if added:
            self.statusBar().showMessage(self.tr("Added to playlist"), 2000)

    def _show_missing_file_error(self, track) -> None:
        """Shows a warning when the audio file for playback is missing.

        Two different texts:
          * regular track — the file_path itself is missing;
          * CUE track — the .cue exists (or not), but the audio file
            referenced by the CUE sheet is missing.
        """
        is_cue = track["cue_start_secs"] is not None

        if is_cue:
            title = self.tr("Audio file is missing")
            message = self._tr(
                "The audio file referenced by the CUE sheet is missing:\n\n%1",
                track["file_path"],
            )
        else:
            title = self.tr("File not found")
            message = self._tr(
                "The file does not exist on disk:\n\n%1",
                track["file_path"],
            )

        QMessageBox.warning(self, title, message)
        self.statusBar().showMessage(title, 3000)

    # ==================================================================
    # "Add to playlist" picker dialog
    # ==================================================================

    def _add_tracks_to_playlist_dialog(self, track_ids: list[int]) -> None:
        if not track_ids:
            return

        dialog = PlaylistPickerDialog(self.db, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        new_name = dialog.new_playlist_name()
        selected_id = dialog.selected_playlist_id()

        if new_name:
            existing = self.db.conn.execute(
                "SELECT id FROM playlists WHERE name = ?", (new_name,)
            ).fetchone()
            if existing:
                reply = QMessageBox.question(
                    self,
                    self.tr("Overwrite playlist"),
                    self._tr(
                        "Playlist “%1” already exists.\nOverwrite it?",
                        new_name,
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            self.db.create_playlist(new_name, track_ids)
            self._refresh_playlists_table()
            self.statusBar().showMessage(
                self._tr(
                    "Playlist “%1” saved (%2 tracks)",
                    new_name, len(track_ids),
                ),
                3000,
            )

        elif selected_id is not None:
            added = self.db.append_to_playlist(selected_id, track_ids)
            row = self.db.conn.execute(
                "SELECT name FROM playlists WHERE id = ?", (selected_id,)
            ).fetchone()
            name = row["name"] if row else "?"
            self._refresh_playlists_table()
            self.statusBar().showMessage(
                self._tr(
                    "Added %1 track(s) to playlist “%2”", added, name
                ),
                3000,
            )

    # ==================================================================
    # Recursive removal from the database
    # ==================================================================

    def _remove_from_playlist_silent(self, track_id: int) -> None:
        """Removes a track from the sidebar without refreshing the UI."""
        try:
            idx = self._playlist_track_ids.index(track_id)
        except ValueError:
            return
        if self._playing_playlist_index == idx:
            self._playing_playlist_index = None
        elif (self._playing_playlist_index is not None
              and self._playing_playlist_index > idx):
            self._playing_playlist_index -= 1
        self._playlist_track_ids.pop(idx)
        self._playlist_tracks.pop(track_id, None)
        self._shuffle_played = {
            (i if i < idx else i - 1)
            for i in self._shuffle_played if i != idx
        }

    def _remove_tracks_by_ids(self, track_ids: list[int], preview: str) -> None:
        """Confirms and soft-deletes the given tracks from the library."""
        if not track_ids:
            return

        reply = QMessageBox.question(
            self,
            self.tr("Remove from library"),
            self._tr(
                "Remove %1 track(s) (%2) from library?\n\n"
                "Files on disk will not be deleted.",
                len(track_ids), preview,
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        for tid in track_ids:
            self.db.remove_track(tid)

        for tid in list(track_ids):
            self._remove_from_playlist_silent(tid)
        self._refresh_playlist_table()

        self._run_search(reset=True)
        self.statusBar().showMessage(
            self._tr(
                "Removed %1 track(s) from library", len(track_ids)
            ),
            3000,
        )
        self._invalidate_search_cache()

    def _remove_track_recursive(self, track) -> None:
        """Recursive removal: if the track has an album - delete the whole
        album; otherwise if it has an artist - all of their tracks;
        otherwise - the single track.
        """
        album = (track["album"] or "").strip()
        artist = (track["artist"] or "").strip()
        album_artist = (track["album_artist"] or artist).strip()

        if album:
            tids = self.db.get_track_ids_for_album("", album, album_artist)
            preview = self._tr("album “%1”", album)
        elif artist:
            tids = self.db.get_track_ids_for_artist("", artist)
            preview = self._tr("artist “%1”", artist)
        else:
            tids = [track["id"]]
            preview = self.tr("this track")

        self._remove_tracks_by_ids(tids, preview)

    def _remove_artist(self, artist_key) -> None:
        if artist_key == UNKNOWN_SENTINEL:
            tids = self.db.get_track_ids_for_artist("", UNKNOWN_LABEL)
            preview = self.tr("unknown artist")
        else:
            tids = self.db.get_track_ids_for_artist("", artist_key)
            preview = self._tr("artist “%1”", artist_key)
        self._remove_tracks_by_ids(tids, preview)

    def _remove_album(self, album_key) -> None:
        if album_key == UNKNOWN_SENTINEL:
            tids = self.db.get_track_ids_for_album("", UNKNOWN_LABEL, "")
            preview = self.tr("unknown album")
        else:
            album, album_artist = album_key
            tids = self.db.get_track_ids_for_album("", album, album_artist)
            preview = self._tr("album “%1”", album)
        self._remove_tracks_by_ids(tids, preview)

    def _remove_artists(self, artist_keys: list) -> None:
        tids = self._get_artists_track_ids(artist_keys)
        if len(artist_keys) == 1:
            k = artist_keys[0]
            preview = (
                self.tr("unknown artist") if k == UNKNOWN_SENTINEL
                else self._tr("artist “%1”", k)
            )
        else:
            preview = self._tr("%1 artists", len(artist_keys))
        self._remove_tracks_by_ids(tids, preview)

    def _remove_albums(self, album_keys: list) -> None:
        tids = self._get_albums_track_ids(album_keys)
        if len(album_keys) == 1:
            k = album_keys[0]
            preview = (
                self.tr("unknown album") if k == UNKNOWN_SENTINEL
                else self._tr("album “%1”", k[0])
            )
        else:
            preview = self._tr("%1 albums", len(album_keys))
        self._remove_tracks_by_ids(tids, preview)

    # ==================================================================
    # Saved playlists (load / delete)
    # ==================================================================

    def _refresh_playlists_table(self) -> None:
        playlists = self.db.get_playlists()
        self.playlistsTable.setRowCount(0)
        self.playlistsTable.setRowCount(len(playlists))
        for row, p in enumerate(playlists):
            name_item = QTableWidgetItem(p["name"])
            name_item.setData(Qt.ItemDataRole.UserRole, p["id"])
            self.playlistsTable.setItem(row, 0, name_item)
            self.playlistsTable.setItem(
                row, 1, QTableWidgetItem(str(p["track_count"]))
            )

    def _on_playlist_row_double_clicked(self, row: int, column: int) -> None:
        item = self.playlistsTable.item(row, 0)
        if item is None:
            return
        playlist_id = item.data(Qt.ItemDataRole.UserRole)
        if playlist_id is None:
            return
        self._load_playlist_by_id(playlist_id)

    def _load_playlist_by_id(self, playlist_id: int) -> None:
        tracks = self.db.get_playlist_tracks(playlist_id)
        if not tracks:
            self.statusBar().showMessage(
                self.tr("Playlist is empty"), 2000
            )
            return
        self._playlist_track_ids = []
        self._playlist_tracks = {}
        for t in tracks:
            tid = t["id"]
            if tid in self._playlist_tracks:
                continue
            self._playlist_track_ids.append(tid)
            self._playlist_tracks[tid] = t
        self._playing_playlist_index = None
        self._shuffle_played = set()
        self._refresh_playlist_table()
        self.statusBar().showMessage(
            self._tr(
                "Loaded %1 tracks", len(self._playlist_track_ids)
            ),
            3000,
        )

    def _delete_playlist(self, playlist_id: int, name: str) -> None:
        reply = QMessageBox.question(
            self,
            self.tr("Delete playlist"),
            self._tr("Delete playlist “%1”?", name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.db.delete_playlist(playlist_id)
        self._refresh_playlists_table()
        self.statusBar().showMessage(
            self._tr("Deleted playlist “%1”", name), 3000
        )

    # ==================================================================
    # Rating
    # ==================================================================

    def _set_track_rating(self, track_id: int, rating: int | None) -> None:
        self.db.set_rating(track_id, rating)

        if track_id in self._playlist_tracks:
            updated = self.db.get_track(track_id)
            if updated is not None:
                self._playlist_tracks[track_id] = updated

        # Update the cell in the tracks table.
        for row in range(self.tracks.rowCount()):
            item = self.tracks.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == track_id:
                if rating is None:
                    text = ""
                elif rating == 0:
                    text = "0"
                else:
                    text = str(rating // 20)
                cell = QTableWidgetItem(text)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tracks.setItem(row, 4, cell)
                break

        self._invalidate_search_cache()

    # ==================================================================
    # Context menus
    # ==================================================================

    def _track_context_menu(self, pos) -> None:
        row = self.tracks.rowAt(pos.y())
        if row < 0:
            return
        item = self.tracks.item(row, 0)
        if item is None:
            return

        clicked_id = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)

        if clicked_id == -1:
            action = menu.addAction(self.tr("Load more results…"))
            action.triggered.connect(self._load_more)
            menu.exec(self.tracks.viewport().mapToGlobal(pos))
            return

        # Collect all selected tracks.
        selected_ids: list[int] = []
        for idx in self.tracks.selectionModel().selectedRows():
            it = self.tracks.item(idx.row(), 0)
            if it is not None:
                tid = it.data(Qt.ItemDataRole.UserRole)
                if tid and tid != -1:
                    selected_ids.append(tid)

        # If the click landed on a non-selected row - work with it alone.
        if clicked_id not in selected_ids:
            selected_ids = [clicked_id]

        single = len(selected_ids) == 1
        primary_id = selected_ids[0]
        primary = self.db.get_track(primary_id)

        # --- Play ---
        if single:
            play_action = menu.addAction(self.tr("Play"))
            play_action.triggered.connect(
                lambda _=False, tid=primary_id: self._play_track_by_id(tid)
            )
        else:
            play_action = menu.addAction(
                self._tr("Play %1 tracks", len(selected_ids))
            )
            play_action.triggered.connect(
                lambda _=False, tids=list(selected_ids):
                self._play_tracks_from_start(tids)
            )

        menu.addSeparator()

        # --- Go to artist / album (single selection only) ---
        if single and primary:
            artist = (primary["artist"] or "").strip()
            goto_artist = menu.addAction(self.tr("Go to artist"))
            if artist:
                goto_artist.triggered.connect(
                    lambda _=False, a=artist: self._goto_artist(a)
                )
            else:
                goto_artist.setEnabled(False)

            album = (primary["album"] or "").strip()
            album_artist = (
                    (primary["album_artist"] or primary["artist"]) or ""
            ).strip()
            goto_album = menu.addAction(self.tr("Go to album"))
            if album:
                goto_album.triggered.connect(
                    lambda _=False, a=album, aa=album_artist:
                    self._goto_album(a, aa)
                )
            else:
                goto_album.setEnabled(False)
        else:
            menu.addAction(self.tr("Go to artist")).setEnabled(False)
            menu.addAction(self.tr("Go to album")).setEnabled(False)

        menu.addSeparator()

        # --- Add to playlist (dialog) ---
        add_pl = menu.addAction(self.tr("Add to playlist"))
        add_pl.triggered.connect(
            lambda _=False, tids=list(selected_ids):
            self._add_tracks_to_playlist_dialog(tids)
        )

        # --- Add to current playlist ---
        if single:
            add_current = menu.addAction(self.tr("Add to current playlist"))
            add_current.triggered.connect(
                lambda _=False, tid=primary_id:
                self._add_tracks_to_current_playlist(tid)
            )
        else:
            add_current = menu.addAction(
                self._tr(
                    "Add %1 tracks to current playlist", len(selected_ids)
                )
            )
            add_current.triggered.connect(
                lambda _=False, tids=list(selected_ids):
                self._add_tracks_to_playlist(tids)
            )

        menu.addSeparator()

        # --- Open directory (single) ---
        if single and primary:
            open_dir = menu.addAction(self.tr("Open directory"))
            open_dir.triggered.connect(
                lambda _=False, t=primary: self._open_directory_for_track(t)
            )
        else:
            menu.addAction(self.tr("Open directory")).setEnabled(False)

        menu.addSeparator()

        # --- Track info (disabled for multi-select) ---
        ti_action = menu.addAction(self.tr("Track info"))
        if single:
            ti_action.triggered.connect(
                lambda _=False, tid=primary_id:
                self._show_track_info_by_id(tid)
            )
        else:
            ti_action.setEnabled(False)

        # --- Remove from library ---
        if single and primary:
            rem_lib = menu.addAction(self.tr("Remove from library"))
            rem_lib.triggered.connect(
                lambda _=False, t=primary: self._remove_track_recursive(t)
            )
        else:
            rem_lib = menu.addAction(
                self._tr(
                    "Remove %1 tracks from library", len(selected_ids)
                )
            )
            rem_lib.triggered.connect(
                lambda _=False, tids=list(selected_ids):
                self._remove_tracks_by_ids(
                    tids, self._tr("%1 tracks", len(tids))
                )
            )

        menu.addSeparator()
        menu.addAction(self.tr("Edit tags")).setEnabled(False)
        menu.exec(self.tracks.viewport().mapToGlobal(pos))

    def _artist_context_menu(self, pos) -> None:
        row = self.artists.rowAt(pos.y())
        if row < 0:
            return
        item = self.artists.item(row, 0)
        if item is None:
            return

        clicked_key = item.data(Qt.ItemDataRole.UserRole)

        selected_keys: list = []
        for idx in self.artists.selectionModel().selectedRows():
            it = self.artists.item(idx.row(), 0)
            if it is not None:
                v = it.data(Qt.ItemDataRole.UserRole)
                if v is not None:
                    selected_keys.append(v)

        if clicked_key not in selected_keys:
            selected_keys = [clicked_key]

        menu = QMenu(self)

        play_all = menu.addAction(self.tr("Play all"))
        play_all.triggered.connect(
            lambda _=False, keys=list(selected_keys):
            self._play_artists(keys)
        )

        add_pl = menu.addAction(self.tr("Add to playlist"))
        add_pl.triggered.connect(
            lambda _=False, keys=list(selected_keys):
            self._add_tracks_to_playlist_dialog(
                self._get_artists_track_ids(keys)
            )
        )

        add_current = menu.addAction(self.tr("Add to current playlist"))
        add_current.triggered.connect(
            lambda _=False, keys=list(selected_keys):
            self._add_artists_to_current_playlist(keys)
        )

        menu.addSeparator()

        rem_lib = menu.addAction(self.tr("Remove from library"))
        rem_lib.triggered.connect(
            lambda _=False, keys=list(selected_keys):
            self._remove_artists(keys)
        )

        if self._selected_artists:
            menu.addSeparator()
            clear_action = menu.addAction(self.tr("Clear filter"))
            clear_action.triggered.connect(self._clear_filters)

        menu.exec(self.artists.viewport().mapToGlobal(pos))

    def _album_context_menu(self, pos) -> None:
        row = self.albums.rowAt(pos.y())
        if row < 0:
            return
        item = self.albums.item(row, 0)
        if item is None:
            return

        clicked_key = item.data(Qt.ItemDataRole.UserRole)

        selected_keys: list = []
        for idx in self.albums.selectionModel().selectedRows():
            it = self.albums.item(idx.row(), 0)
            if it is not None:
                v = it.data(Qt.ItemDataRole.UserRole)
                if v is not None:
                    selected_keys.append(v)

        if clicked_key not in selected_keys:
            selected_keys = [clicked_key]

        menu = QMenu(self)

        play_album = menu.addAction(self.tr("Play album"))
        play_album.triggered.connect(
            lambda _=False, keys=list(selected_keys):
            self._play_albums(keys)
        )

        add_pl = menu.addAction(self.tr("Add to playlist"))
        add_pl.triggered.connect(
            lambda _=False, keys=list(selected_keys):
            self._add_tracks_to_playlist_dialog(
                self._get_albums_track_ids(keys)
            )
        )

        add_current = menu.addAction(self.tr("Add to current playlist"))
        add_current.triggered.connect(
            lambda _=False, keys=list(selected_keys):
            self._add_albums_to_current_playlist(keys)
        )

        menu.addSeparator()

        rem_lib = menu.addAction(self.tr("Remove from library"))
        rem_lib.triggered.connect(
            lambda _=False, keys=list(selected_keys):
            self._remove_albums(keys)
        )

        if self._selected_albums:
            menu.addSeparator()
            clear_action = menu.addAction(self.tr("Clear filter"))
            clear_action.triggered.connect(self._clear_filters)

        menu.exec(self.albums.viewport().mapToGlobal(pos))

    def _playlist_context_menu(self, pos) -> None:
        """Context menu of the sidebar."""
        menu = QMenu(self)

        row = self.currentPlaylistTable.rowAt(pos.y())
        track_id = None
        track = None
        if row >= 0:
            item = self.currentPlaylistTable.item(row, 0)
            if item is not None:
                track_id = item.data(Qt.ItemDataRole.UserRole)
                if track_id is not None:
                    track = self._playlist_tracks.get(track_id)

        if track is not None:
            # --- Play ---
            play_action = menu.addAction(self.tr("Play"))
            play_action.triggered.connect(
                lambda _=False, tid=track_id: self._play_track_by_id(tid)
            )

            menu.addSeparator()

            # --- Go to artist ---
            artist = (track["artist"] or "").strip()
            goto_artist = menu.addAction(self.tr("Go to artist"))
            if artist:
                goto_artist.triggered.connect(
                    lambda _=False, a=artist: self._goto_artist(a)
                )
            else:
                goto_artist.setEnabled(False)

            # --- Go to album ---
            album = (track["album"] or "").strip()
            album_artist = (
                    (track["album_artist"] or track["artist"]) or ""
            ).strip()
            goto_album = menu.addAction(self.tr("Go to album"))
            if album:
                goto_album.triggered.connect(
                    lambda _=False, a=album, aa=album_artist:
                    self._goto_album(a, aa)
                )
            else:
                goto_album.setEnabled(False)

            # --- Open directory ---
            open_dir = menu.addAction(self.tr("Open directory"))
            open_dir.triggered.connect(
                lambda _=False, t=track: self._open_directory_for_track(t)
            )

            menu.addSeparator()

            # --- Add to playlist (dialog) ---
            add_pl = menu.addAction(self.tr("Add to playlist"))
            add_pl.triggered.connect(
                lambda _=False, tid=track_id:
                self._add_tracks_to_playlist_dialog([tid])
            )

            # --- Remove from playlist ---
            rem_pl = menu.addAction(self.tr("Remove from playlist"))
            rem_pl.triggered.connect(
                lambda _=False, tid=track_id:
                self._remove_from_playlist(tid)
            )

            menu.addSeparator()

            # --- Remove from library (recursive) ---
            rem_lib = menu.addAction(self.tr("Remove from library"))
            rem_lib.triggered.connect(
                lambda _=False, t=track: self._remove_track_recursive(t)
            )

            # --- Track info ---
            track_info_action = menu.addAction(self.tr("Track info"))
            track_info_action.triggered.connect(
                lambda _=False, tid=track_id:
                self._show_track_info_by_id(tid)
            )

            menu.addSeparator()

        # Clear list - always present.
        clear_action = menu.addAction(self.tr("Clear list"))
        clear_action.setEnabled(bool(self._playlist_track_ids))
        clear_action.triggered.connect(self._clear_playlist)

        menu.exec(self.currentPlaylistTable.viewport().mapToGlobal(pos))

    def _playlists_context_menu(self, pos) -> None:
        row = self.playlistsTable.rowAt(pos.y())
        if row < 0:
            return
        item = self.playlistsTable.item(row, 0)
        if item is None:
            return

        playlist_id = item.data(Qt.ItemDataRole.UserRole)
        playlist_name = item.text()

        menu = QMenu(self)

        load_action = menu.addAction(self.tr("Load"))
        load_action.triggered.connect(
            lambda _=False, pid=playlist_id: self._load_playlist_by_id(pid)
        )

        menu.addSeparator()

        remove_action = menu.addAction(self.tr("Remove"))
        remove_action.triggered.connect(
            lambda _=False, pid=playlist_id, name=playlist_name:
            self._delete_playlist(pid, name)
        )

        menu.exec(self.playlistsTable.viewport().mapToGlobal(pos))

    # ==================================================================
    # Track info dialog
    # ==================================================================

    def _show_track_info_by_id(self, track_id: int) -> None:
        """Opens the full track info window."""
        track = self.db.get_track(track_id)
        if track is None:
            self.statusBar().showMessage(
                self.tr("Track not found"), 2000
            )
            return
        dialog = TrackInfoDialog(track, self)
        dialog.exec()

    # ==================================================================
    # Event filter (trackInfo resize)
    # ==================================================================

    def eventFilter(self, obj, event) -> bool:
        # --- Global Space / Left / Right handling ---
        # Only when the main window is the active window (skips modal
        # dialogs, popup menus, and other top-level windows), and no text
        # input is focused.
        if (
                event.type() == QEvent.Type.KeyPress
                and self.isActiveWindow()
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and not self._is_text_input_focused()
        ):
            key = event.key()
            if key == Qt.Key.Key_Space:
                self._on_play_pause_shortcut()
                return True
            if key == Qt.Key.Key_Left:
                self._seek_relative_us(-5_000_000)
                return True
            if key == Qt.Key.Key_Right:
                self._seek_relative_us(5_000_000)
                return True

        # --- trackInfo resize ---
        if obj is self.trackInfo and event.type() == QEvent.Type.Resize:
            if self._track_info_track is not None:
                self._render_track_info_page()

        return super().eventFilter(obj, event)

    # ==================================================================
    # Shutdown
    # ==================================================================

    def closeEvent(self, event) -> None:
        # Disconnect worker signals so they do not fire after close.
        for worker in list(self._search_workers):
            try:
                worker.finished_with_result.disconnect()
            except (RuntimeError, TypeError):
                pass
            if worker.isRunning():
                worker.wait(2000)
        self._search_workers.clear()

        self._finalize_current_track_stats()
        self._track_info_timer.stop()

        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.requestInterruption()
            self._scan_worker.wait(3000)

        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

        self._save_window_state()

        self._position_timer.stop()
        try:
            self.player.stop()
        except AudioPlayerError:
            pass
        self.player.destroy()
        self.db.close()
        super().closeEvent(event)

    # ==================================================================
    # Translation helper
    # ==================================================================

    def _tr(self, source: str, *args) -> str:
        """Shorthand for self.tr(source) with %1, %2, … placeholder
        substitution. Qt Linguist recognizes the %N placeholders in the
        source strings.
        """
        text = self.tr(source)
        for idx, value in enumerate(args, start=1):
            text = text.replace(f"%{idx}", str(value))
        return text
