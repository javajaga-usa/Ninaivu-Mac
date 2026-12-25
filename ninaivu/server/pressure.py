"""How much of the computer the background analysis may take *right now*.

The machine's plan sizes the job engine (server/tuning.py): on the home Mac
Studio, every logical core. That is right for a night with
nobody about, and wrong for the minute somebody opens the gallery while a
phone is backing up and the memory is running short. Then the workers held
every core between them, and a page that reads the index for half a second
waited for a core as well.

So the engine asks, as it hands out work, how many of its workers may be busy
now (:meth:`Pressure.room`), and the answer follows three things:

the household
    While somebody is using the family app, or a phone is sending its
    photographs, :data:`RESERVE_SHARE` of the cores (at least
    :data:`RESERVE_LEAST`) are kept for them: the gallery's pages, the
    thumbnails and the phone's uploads come first.
the rest of the computer
    What other programs are using (server/idle.py) is left to them.
the memory
    macOS's own memory pressure level (runtime/mac_pressure.py) counts as well
    as the figures: "warning" as low, "critical" as short.
    With less than :data:`LOW_MEMORY` free, half the workers; with less than
    :data:`SHORT_MEMORY` free the analysis makes way altogether
    (:meth:`Pressure.hold`): the job engine then ends its worker processes,
    which is what gives the memory back, and starts afresh when there is
    room again.
the heat
    When macOS says this Mac is hot, half the workers; too hot, and the
    analysis waits until it has cooled.

Never fewer than one worker while the analysis is allowed at all, so a busy
household slows it down rather than stopping it. Maintenance mode (the
administrators' downtime) is not held back here: the caller does not ask then.

Read from ``psutil``, at most every :data:`SAMPLE_SECONDS`; without it the
answer is the size asked about, as before.
"""
from __future__ import annotations

import math
import os
import threading
import time
from typing import Any, Callable

from ..runtime import mac_pressure
from ..words import said

__all__ = ["Pressure", "RESERVE_SHARE", "RESERVE_LEAST", "LOW_MEMORY", "SHORT_MEMORY"]

GB = 1024 ** 3

#: The share of the cores kept for the household while it is about.
RESERVE_SHARE = 0.25
#: And never fewer cores than this.
RESERVE_LEAST = 2
#: Free memory under which half the workers are given work: this share of the
#: memory, and never less than the bytes beside it (whichever is larger).
LOW_MEMORY = (0.15, 3 * GB)
#: Free memory under which the analysis makes way altogether: the whole Mac,
#: every program counted, at 90 % in use (tuning.MEMORY_FRACTION).
SHORT_MEMORY = (0.10, int(1.5 * GB))
#: The least time between two readings of the memory.
SAMPLE_SECONDS = 2.0


def _memory() -> tuple[int, int] | None:
    """Free (available) and total memory in bytes, or None."""
    try:
        import psutil                                        # noqa: PLC0415
        reading = psutil.virtual_memory()
        return int(reading.available), int(reading.total)
    except Exception:                                        # noqa: BLE001 - no reading
        return None


def _levels() -> tuple[int | None, int | None]:
    """macOS's own thermal and memory pressure levels."""
    return mac_pressure.thermal(), mac_pressure.memory()


def _bar(total: int, rule: tuple[float, int]) -> int:
    share, least = rule
    return max(int(total * share), int(least))


class Pressure:
    """What the household and the memory leave for the analysis."""

    def __init__(self, workload: Any = None, *, memory: Callable[[], tuple[int, int] | None] = _memory,
                 cores: int | None = None, clock: Callable[[], float] = time.monotonic,
                 levels: Callable[[], tuple[int | None, int | None]] | None = None) -> None:
        self.workload = workload
        self._memory = memory
        # A caller with memory figures of its own is not asking about this Mac.
        self._levels = levels or (_levels if memory is _memory else lambda: (None, None))
        self._level: tuple[int | None, int | None] = (None, None)
        self._cores = cores
        self._clock = clock
        self._lock = threading.Lock()
        self._read_at = -1e18
        self._reading: tuple[int, int] | None = None

    @property
    def cores(self) -> int:
        return max(1, int(self._cores or os.cpu_count() or 1))

    def memory(self) -> tuple[int, int] | None:
        """Free and total memory, read again when the last reading is old."""
        now = self._clock()
        with self._lock:
            if now - self._read_at >= SAMPLE_SECONDS:
                self._read_at = now
                self._reading = self._memory()
                self._level = self._levels()
            return self._reading

    def levels(self) -> tuple[int | None, int | None]:
        """macOS's thermal and memory pressure levels, read with the memory."""
        self.memory()
        return self._level

    def household(self) -> bool:
        """Somebody using the family app, or a phone backing up."""
        workload = self.workload
        if workload is None:
            return False
        try:
            return bool(workload.browsing() or workload.phone_backup())
        except Exception:                                    # noqa: BLE001
            return False

    def _others(self) -> float:
        workload = self.workload
        others = getattr(workload, "others", None)
        if others is None:
            return 0.0
        try:
            share = others.share(30.0)
        except Exception:                                    # noqa: BLE001
            return 0.0
        return float(share or 0.0)

    def memory_short(self) -> bool:
        if (self.levels()[1] or 0) >= mac_pressure.CRITICAL:
            return True
        reading = self.memory()
        if reading is None:
            return False
        free, total = reading
        return total > 0 and free < _bar(total, SHORT_MEMORY)

    def hold(self) -> str | None:
        """Why the analysis should make way altogether, or None."""
        if self.memory_short():
            return said("the computer is short of memory")
        if (self.levels()[0] or 0) >= mac_pressure.TOO_HOT:
            return said("the Mac is too hot")
        return None

    def room(self, size: int) -> int:
        """How many of *size* workers may be given work now (1 to *size*)."""
        size = max(1, int(size))
        cores = self.cores
        limit = size
        if self.household():
            keep = max(RESERVE_LEAST, math.ceil(cores * RESERVE_SHARE))
            limit = min(limit, cores - keep)
        others = self._others()
        if others > 0.05:
            # What other programs use is theirs: the workers take what is left.
            limit = min(limit, math.floor(cores * (1.0 - others)))
        reading = self.memory()
        if reading is not None:
            free, total = reading
            if total > 0 and free < _bar(total, LOW_MEMORY):
                limit = min(limit, size // 2)
        heat, pressed = self.levels()
        if (heat or 0) >= mac_pressure.HOT or (pressed or 0) >= mac_pressure.WARNING:
            limit = min(limit, size // 2)
        return max(1, min(size, limit))

    def snapshot(self) -> dict[str, Any]:
        reading = self.memory()
        free, total = reading if reading is not None else (None, None)
        return {"household": self.household(), "free_memory": free, "total_memory": total,
                "memory_short": self.memory_short(), "cores": self.cores,
                "heat": self.levels()[0]}
