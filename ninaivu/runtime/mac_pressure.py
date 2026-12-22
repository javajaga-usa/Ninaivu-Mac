"""What macOS itself says about this Mac's heat and memory.

psutil reads neither well on Apple silicon: it has no temperature sensors
there, so nothing slowed down for a hot Mac, and its "available" memory does
not know what macOS has compressed or can take back. macOS keeps its own
verdict on both, the ones it slows itself down by, and any program may read
them without asking for permission:

* the thermal level, by the Darwin notification
  ``com.apple.system.thermalpressurelevel``;
* the memory pressure level, by ``sysctl kern.memorystatus_vm_pressure_level``
  (the colour of Activity Monitor's memory graph).

Each reading takes microseconds. Every one is None where it cannot be made.
"""
from __future__ import annotations

import ctypes
import sys
import threading

__all__ = ["thermal", "memory", "COOL", "WARM", "HOT", "TOO_HOT", "NORMAL", "WARNING", "CRITICAL"]

#: The thermal levels, which macOS calls nominal, moderate, heavy and
#: trapping. A Mac at full work is often moderate, and well: nothing slows
#: for that.
COOL, WARM, HOT, TOO_HOT = 0, 1, 2, 3
#: The memory pressure levels, as the kernel numbers them.
NORMAL, WARNING, CRITICAL = 1, 2, 4

_THERMAL = b"com.apple.system.thermalpressurelevel"
_MEMORY = b"kern.memorystatus_vm_pressure_level"

_lock = threading.Lock()
_token: ctypes.c_int | None = None
_system: ctypes.CDLL | None = None


def _library() -> ctypes.CDLL | None:
    global _system
    if _system is None and sys.platform == "darwin":
        _system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    return _system


def thermal() -> int | None:
    """:data:`COOL`, :data:`WARM` :data:`HOT` or :data:`TOO_HOT` (or more), or None."""
    global _token
    try:
        with _lock:
            system = _library()
            if system is None:
                return None
            if _token is None:
                token = ctypes.c_int()
                if system.notify_register_check(_THERMAL, ctypes.byref(token)) != 0:
                    return None
                _token = token
            state = ctypes.c_uint64()
            if system.notify_get_state(_token, ctypes.byref(state)) != 0:
                return None
            return int(state.value)
    except (OSError, AttributeError):
        return None


def memory() -> int | None:
    """:data:`NORMAL`, :data:`WARNING` or :data:`CRITICAL`, or None."""
    try:
        with _lock:
            system = _library()
            if system is None:
                return None
            level = ctypes.c_int()
            size = ctypes.c_size_t(ctypes.sizeof(level))
            if system.sysctlbyname(_MEMORY, ctypes.byref(level), ctypes.byref(size), None,
                                   ctypes.c_size_t(0)) != 0:
                return None
            return int(level.value)
    except (OSError, AttributeError):
        return None
