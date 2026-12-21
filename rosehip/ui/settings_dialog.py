# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""settings_dialog.py - Rosehip preferences dialog (UI in SettingsDialog.ui)."""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtUiTools import loadUiType
from PySide6.QtWidgets import QDialog

from rosehip.settings import Settings

Ui_SettingsDialog, _UiBase = loadUiType("ui/SettingsDialog.ui")

# Encoding names offered in the combo box. These are Python codec
# identifiers, not user-facing text - they are shown verbatim.
COMMON_ENCODINGS = [
    "utf-8",
    "utf-8-sig",
    "utf-16",
    "windows-1251",
    "windows-1252",
    "koi8-r",
    "shift_jis",
    "euc-jp",
    "gbk",
    "gb18030",
    "big5",
    "euc-kr",
    "iso-8859-1",
]


class SettingsDialog(QDialog, Ui_SettingsDialog):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self._settings = settings

        # --- CUE fallback encoding ---
        self.cueEncodingCombo.addItems(COMMON_ENCODINGS)
        self.cueEncodingCombo.setCurrentText(
            settings.cue_fallback_encoding or "utf-8"
        )

        # --- Tracks per page ---
        # The QSpinBox has minimum=0 in the .ui file, so negative values
        # cannot be entered by the user. 0 disables pagination.
        page_size = settings.tracks_page_size
        if not isinstance(page_size, int) or page_size < 0:
            page_size = 1000
        self.pageSizeSpinBox.setValue(page_size)

        # --- Cover size limit ---
        cover_size = settings.cover_max_size_kb
        if not isinstance(cover_size, int) or cover_size < 0:
            cover_size = 512
        self.coverSizeSpinBox.setValue(cover_size)

        # --- Track display format ---
        self.trackFormatEdit.setText(
            settings.track_display_format or "%A - %t"
        )

        self.buttonBox.accepted.connect(self.accept)
        self.buttonBox.rejected.connect(self.reject)

    def result_settings(self) -> Settings:
        """Returns a copy of the original settings with the user's changes
        applied."""
        value = self.cueEncodingCombo.currentText().strip() or "utf-8"
        fmt = self.trackFormatEdit.text().strip() or "%A - %t"
        return replace(
            self._settings,
            cue_fallback_encoding=value,
            tracks_page_size=self.pageSizeSpinBox.value(),
            cover_max_size_kb=self.coverSizeSpinBox.value(),
            track_display_format=fmt,
        )
