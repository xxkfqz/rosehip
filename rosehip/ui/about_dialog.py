# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: <YEAR> <AUTHOR>

"""about_dialog.py — Rosehip "About" dialog."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtUiTools import loadUiType
from PySide6.QtWidgets import QDialog

try:
    from rosehip import __version__
except ImportError:
    __version__ = "0.1.0"

Ui_AboutDialog, _UiBase = loadUiType("ui/AboutDialog.ui")

# Repository URL — placeholder, replace with the real one later.
REPOSITORY_URL = "https://github.com/xxkfqz/rosehip"

# Canonical MIT License text.
LICENSE_URL = "https://opensource.org/licenses/MIT"

# Application icons directory, resolved relative to the rosehip package
# root so it works both when running from source and when installed.
ICONS_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons"

# Third-party components: (name, license identifier).
# Keep in sync with THIRD_PARTY_NOTICES.md. When both places start
# duplicating too much, move this list into rosehip/dependencies.py and
# import it from both.
DEPENDENCIES = [
    ("PySide6 (Qt)", "LGPL-3.0-only"),
    ("FFmpeg", "LGPL-2.1-or-later"),
    ("TagLib", "LGPL-2.1 / MPL-1.1"),
    ("pytaglib", "GPL-3.0-only"),
    ("pylibcue", "GPL-2.0-only"),
    ("PipeWire", "MIT"),
    ("SQLite", "Public Domain"),
    ("romanizer", "MIT"),
    ("chardet", "LGPL-2.1"),
]

# Name of the plain-text notices file shipped with the source tree.
NOTICES_FILE = "THIRD_PARTY_NOTICES.md"


class AboutDialog(QDialog, Ui_AboutDialog):
    """The "About Rosehip" dialog.

    Shows the application icon, name and version, a clickable link to
    the repository, license information, and a list of third-party
    dependencies with their licenses.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)

        self._setup_icon()
        self._setup_version()
        self._setup_links()
        self._setup_dependencies()
        self._setup_notices()

        self.buttonBox.rejected.connect(self.reject)

    # ==================================================================
    # Setup
    # ==================================================================

    def _setup_icon(self) -> None:
        icon_path = ICONS_DIR / "rosehip.svg"
        if icon_path.is_file():
            pixmap = QIcon(str(icon_path)).pixmap(96, 96)
            self.iconLabel.setPixmap(pixmap)

    def _setup_version(self) -> None:
        self.versionLabel.setText(
            self.tr("Version %1").replace("%1", __version__)
        )

    def _setup_links(self) -> None:
        self.repoLinkLabel.setText(
            f'<a href="{REPOSITORY_URL}">{self.tr("Repository")}</a>'
        )
        self.licenseLinkLabel.setText(
            f'<a href="{LICENSE_URL}">{self.tr("MIT License")}</a>'
        )

    def _setup_dependencies(self) -> None:
        rows = "".join(
            f"<tr><td>{name}</td><td>{lic}</td></tr>"
            for name, lic in DEPENDENCIES
        )
        html = (
            '<table cellpadding="4" cellspacing="0" '
            'style="border-collapse: collapse;" width="100%">'
            "<tr>"
            f"<th align='left'>{self.tr('Component')}</th>"
            f"<th align='left'>{self.tr('License')}</th>"
            "</tr>"
            f"{rows}"
            "</table>"
        )
        self.dependenciesView.setHtml(html)

    def _setup_notices(self) -> None:
        self.noticesLabel.setText(
            self.tr("Full notices: %1").replace("%1", NOTICES_FILE)
        )
