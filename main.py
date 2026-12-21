# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""main.py - Rosehip entry point."""
from __future__ import annotations

import signal
import sys

from PySide6.QtGui import QIcon
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from rosehip.ui.main_window import RosehipMainWindow
from rosehip.settings import load_settings

ICONS_DIR = Path(__file__).resolve().parent / "rosehip" / "assets" / "icons"


def _install_signal_handlers(window: RosehipMainWindow, app: QApplication) -> None:
    """Installs SIGTERM/SIGINT handlers for graceful shutdown.

    The Qt event loop is C++, so Python signal handlers are not invoked
    until Python code runs. A periodic no-op QTimer creates the execution
    points at which Python processes pending signals.
    """

    def _handler(signum, frame):
        # Defer close() to the next event-loop iteration.
        QTimer.singleShot(0, window, window.close)

    signal.signal(signal.SIGTERM, _handler)
    signal.signal(signal.SIGINT, _handler)

    timer = QTimer(app)
    timer.setInterval(250)
    timer.timeout.connect(lambda: None)
    timer.start()
    app._signal_timer = timer  # keep a reference alive


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("Rosehip")
    app.setDesktopFileName("rosehip")
    app.setWindowIcon(QIcon(str(ICONS_DIR / "rosehip.svg")))

    settings = load_settings()
    window = RosehipMainWindow(settings=settings)

    _install_signal_handlers(window, app)

    if settings.window_is_maximized:
        window.showMaximized()
    else:
        window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
