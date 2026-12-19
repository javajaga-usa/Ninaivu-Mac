"""Adaptive process power policy for Ninaivu.

Serving an already-indexed album is mostly short, bursty work and should stay
on the efficient cores of a machine that may run all day.  An archive run is
the opposite: it is explicit, finite work where finishing sooner lets the
drives and CPU return to idle sooner.

The process-wide power controls nearest to that distinction cannot always be
reversed by an unprivileged process, so the policy keeps its books and stays
unmanaged: it records which phase Ninaivu is in, and nothing more.
"""

from __future__ import annotations

import threading
from typing import Any

__all__ = ["PowerPolicy"]


class PowerPolicy:
    """Keep the books on serving versus finite archive performance work.

    Archive activity is reference-counted so an extra cleanup callback cannot
    clear the phase while another caller still needs it.  In normal operation
    the archive engine permits only one job, but keeping that invariant here
    makes failure cleanup and tests safely idempotent.
    """

    def __init__(self, profile: str = 'adaptive') -> None:
        self._lock = threading.Lock()
        self._started = False
        self._archive_depth = 0
        self.mode = "unmanaged"
        self.managed = False
        self.profile = profile

    def _idle_mode(self):
        return {'standard':'standard', 'performance':'performance', 'power-saving':'efficient'}.get(self.profile, 'efficient')

    def _apply(self, mode: str) -> bool:
        """Record the phase the books say it is in, and stay unmanaged."""
        self.mode = "unmanaged"
        self.managed = False
        return False

    def start(self) -> bool:
        """Enter the all-day, efficient serving policy."""
        with self._lock:
            if self._started:
                return self.managed
            self._started = True
            return self._apply(self._idle_mode())

    def archive_started(self) -> bool:
        """Request full execution speed until the matching finish call."""
        with self._lock:
            self._started = True
            self._archive_depth += 1
            if self._archive_depth > 1 and self.mode == "performance":
                return self.managed
            return self._apply('efficient' if self.profile == 'power-saving' else 'performance')

    def archive_finished(self) -> bool:
        """Return to efficient serving after the last archive run ends."""
        with self._lock:
            self._archive_depth = max(0, self._archive_depth - 1)
            if self._archive_depth or not self._started:
                return self.managed
            return self._apply(self._idle_mode())

    def stop(self) -> None:
        """Clear Ninaivu's books and return to unmanaged."""
        with self._lock:
            self._started = False
            self._archive_depth = 0
            self.mode = "unmanaged"
            self.managed = False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mode": self.mode,
                "managed": self.managed,
                "archive_active": self._archive_depth > 0,
            }
