# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 xxkfqz

"""audio_player.py - Qt wrapper around librosehip.so."""
from __future__ import annotations

import ctypes
import os
import weakref
from ctypes import c_void_p, c_char_p, c_int, c_int64, c_bool, CFUNCTYPE

from PySide6.QtCore import QObject, Signal

# The path can be overridden via the ROSЕHIP_LIB environment variable.
_LIB_PATH = os.environ.get("ROSEHIP_LIB", "./librosehip.so")
_lib = ctypes.CDLL(_LIB_PATH)

AP_SIGNAL_END_OF_STREAM = 1
AP_SIGNAL_ERROR = 2

SIGNAL_CB = CFUNCTYPE(None, c_int, c_int, c_void_p)

_lib.ap_create.restype = c_void_p
_lib.ap_create.argtypes = []

_lib.ap_destroy.restype = None
_lib.ap_destroy.argtypes = [c_void_p]

_lib.ap_open.restype = c_int
_lib.ap_open.argtypes = [c_void_p, c_char_p]

_lib.ap_close.restype = c_int
_lib.ap_close.argtypes = [c_void_p]

_lib.ap_play.restype = c_int
_lib.ap_play.argtypes = [c_void_p]

_lib.ap_play_segment.restype = c_int
_lib.ap_play_segment.argtypes = [c_void_p, c_int64, c_int64]

_lib.ap_pause.restype = c_int
_lib.ap_pause.argtypes = [c_void_p]

_lib.ap_stop.restype = c_int
_lib.ap_stop.argtypes = [c_void_p]

_lib.ap_get_duration_us.restype = c_int
_lib.ap_get_duration_us.argtypes = [c_void_p, ctypes.POINTER(c_int64)]

_lib.ap_get_position_us.restype = c_int
_lib.ap_get_position_us.argtypes = [c_void_p, ctypes.POINTER(c_int64)]

_lib.ap_seek.restype = c_int
_lib.ap_seek.argtypes = [c_void_p, c_int64]

_lib.ap_set_signal_callback.restype = None
_lib.ap_set_signal_callback.argtypes = [c_void_p, SIGNAL_CB, c_void_p]

_lib.ap_get_last_error.restype = c_char_p
_lib.ap_get_last_error.argtypes = [c_void_p]

_lib.ap_is_playing.restype = c_bool
_lib.ap_is_playing.argtypes = [c_void_p]


class AudioPlayerError(Exception):
    """Raised when librosehip.so reports an error or the handle is invalid."""


class AudioPlayer(QObject):
    """Wrapper around librosehip.so.

    Signals:
        end_of_stream - playback has finished
        error_occurred(int) - player/decoder error
    """

    end_of_stream = Signal()
    error_occurred = Signal(int)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)

        self._handle = _lib.ap_create()
        if not self._handle:
            raise AudioPlayerError(self.tr("ap_create failed"))

        # Use weakref to break the cycle: self → callback → bound method → self.
        self_ref = weakref.ref(self)

        def trampoline(signal: int, signal_data: int, userdata) -> None:
            obj = self_ref()
            if obj is None:
                return
            try:
                if signal == AP_SIGNAL_END_OF_STREAM:
                    obj.end_of_stream.emit()
                elif signal == AP_SIGNAL_ERROR:
                    obj.error_occurred.emit(signal_data)
            except RuntimeError:
                # QObject already destroyed (window closing) - silently ignore.
                pass

        self._cb = SIGNAL_CB(trampoline)
        _lib.ap_set_signal_callback(self._handle, self._cb, None)

    # ---------- File ----------

    def open(self, filepath: str) -> None:
        if _lib.ap_open(self._handle, filepath.encode("utf-8")) < 0:
            raise AudioPlayerError(self._err())

    def close(self) -> None:
        if _lib.ap_close(self._handle) < 0:
            raise AudioPlayerError(self._err())

    # ---------- Playback transport ----------

    def play(self) -> None:
        if _lib.ap_play(self._handle) < 0:
            raise AudioPlayerError(self._err())

    def play_segment(self, start_us: int, duration_us: int) -> None:
        if _lib.ap_play_segment(self._handle, start_us, duration_us) < 0:
            raise AudioPlayerError(self._err())

    def pause(self) -> None:
        if _lib.ap_pause(self._handle) < 0:
            raise AudioPlayerError(self._err())

    def stop(self) -> None:
        if _lib.ap_stop(self._handle) < 0:
            raise AudioPlayerError(self._err())

    # ---------- Position ----------

    def seek(self, position_us: int) -> None:
        if _lib.ap_seek(self._handle, position_us) < 0:
            raise AudioPlayerError(self._err())

    def get_position_us(self) -> int:
        d = c_int64()
        if _lib.ap_get_position_us(self._handle, ctypes.byref(d)) < 0:
            raise AudioPlayerError(self._err())
        return d.value

    def get_duration_us(self) -> int:
        d = c_int64()
        if _lib.ap_get_duration_us(self._handle, ctypes.byref(d)) < 0:
            raise AudioPlayerError(self._err())
        return d.value

    # ---------- State ----------

    def is_playing(self) -> bool:
        return bool(_lib.ap_is_playing(self._handle))

    # ---------- Internal ----------

    def _err(self) -> str:
        # The error text comes from the C side (ap_get_last_error); it is
        # not translatable from Python - localize it in the C library or
        # prefix it at the call site.
        return _lib.ap_get_last_error(self._handle).decode("utf-8")

    def destroy(self) -> None:
        """Explicitly release C resources. Call before closing the window."""
        if getattr(self, "_handle", None):
            _lib.ap_destroy(self._handle)
            self._handle = None
