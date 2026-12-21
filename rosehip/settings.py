# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""settings.py - Rosehip application settings (JSON)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields
from typing import Any

DEFAULT_SETTINGS_PATH = os.path.expanduser("~/.config/rosehip/settings.json")


@dataclass
class Settings:
    """Player settings. Every field has a sensible default."""
    cue_fallback_encoding: str = "utf-8"
    db_path: str = "music.db"
    tracks_page_size: int = 1000
    cover_max_size_kb: int = 1024
    track_display_format: str = "%A - %t"

    # Main window state (base64-encoded QByteArray).
    window_geometry: str | None = None
    window_is_maximized: bool = False
    splitter_main_state: str | None = None
    splitter_right_state: str | None = None


_instance: Settings | None = None


# ---------- Reading ----------

def load_settings(path: str = DEFAULT_SETTINGS_PATH) -> Settings:
    """Loads settings from a JSON file.

    A missing, unreadable, or malformed file falls back to defaults.
    Unknown keys are silently ignored so that forward-compatible configs
    do not break the older version.
    """
    global _instance

    data: dict[str, Any] = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            data = loaded
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass

    valid = {f.name for f in fields(Settings)}
    kwargs = {k: v for k, v in data.items() if k in valid}

    try:
        settings = Settings(**kwargs)
    except TypeError:
        settings = Settings()

    # Sanitize numeric fields: a hand-edited JSON must not break the app.
    if not isinstance(settings.tracks_page_size, int) or settings.tracks_page_size < 0:
        settings.tracks_page_size = 1000

    if not isinstance(
            settings.cover_max_size_kb,
            int,
    ) or settings.cover_max_size_kb < 0:
        settings.cover_max_size_kb = 1024

    _instance = settings
    return settings


def get_settings() -> Settings:
    """Returns the currently cached settings.

    Lazily loads them from disk on the first call.
    """
    if _instance is None:
        return load_settings()
    return _instance


# ---------- Writing ----------

def save_settings(settings: Settings, path: str = DEFAULT_SETTINGS_PATH) -> None:
    """Persists settings to a JSON file, creating parent directories if needed."""
    dirname = os.path.dirname(path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(
            {f.name: getattr(settings, f.name) for f in fields(settings)},
            f, indent=2, ensure_ascii=False,
        )


# ---------- Application ----------

def apply_settings(settings: Settings) -> None:
    """Applies settings to subsystems (currently only TagReader)."""
    # Lazy import - tag_reader must not import settings at module level
    # to avoid a circular dependency.
    from rosehip.tag_reader import TagReader
    TagReader.configure(
        cue_fallback_encoding=settings.cue_fallback_encoding,
    )


def update_settings(
    settings: Settings, path: str = DEFAULT_SETTINGS_PATH,
) -> None:
    """Composite update: persist, apply, and refresh the cached instance.

    Use this whenever the user changes a preference, so that both the
    JSON file and the running application stay in sync.
    """
    global _instance
    save_settings(settings, path)
    _instance = settings
    apply_settings(settings)
