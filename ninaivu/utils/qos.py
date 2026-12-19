"""Telling macOS which of Ninaivu's work can wait for the household.

Apple silicon schedules by quality of service: a thread marked *utility* still
runs on every performance core when the machine is free, and gives way at
once to the threads answering a person (the gallery's requests, which keep
the default). Marking the background analysis — the job engine's worker
processes, the descriptions, the best-frame judging — as utility lets the
indexer use the whole M5 Max overnight and still keep the gallery quick
while somebody is scrolling it. The I/O it does is lowered alongside, so a
scan's reads queue behind a video being streamed.

It is a hint the kernel honours, needs no rights, and does nothing off a Mac.
"""
from __future__ import annotations

import ctypes
import sys
import threading

#: qos_class_t values from <sys/qos.h>.
QOS_CLASS_UTILITY = 0x11

_done = threading.local()


def background_work() -> bool:
    """Mark the calling thread as utility work; True when macOS took it."""
    if sys.platform != "darwin" or getattr(_done, "marked", False):
        return bool(getattr(_done, "marked", False))
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        setter = libc.pthread_set_qos_class_self_np
        setter.argtypes = [ctypes.c_uint, ctypes.c_int]
        setter.restype = ctypes.c_int
        _done.marked = setter(QOS_CLASS_UTILITY, 0) == 0
    except (OSError, AttributeError):
        _done.marked = False
    return _done.marked
