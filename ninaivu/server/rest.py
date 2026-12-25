"""Three gears, changed by themselves: full power, ready, and at rest.

Nobody chooses a performance profile (server/tuning.py). What Ninaivu does
follows what is asked of it:

**full power**
    Background analysis is running: every core and as much memory as the work
    can use, up to 90 % of the Mac's (server/tuning.py, server/pressure.py),
    with cores kept back while somebody is using the family app.
**ready**
    Somebody has used the family app in the last :data:`AFTER`. What makes the
    pages answer at once stays in memory: the search vectors (660 MB for
    195,000 photographs) and the loaded search model.
**at rest**
    Nobody has for that long. Those are let go of and the memory goes back to
    the Mac. The first thing anybody asks for brings them back in the
    background, in a second or two; the page itself never waits for it.

Only what serves *people* rests. Background work is no reason to stay ready,
and rest is no reason to hold it back: the hours when nobody is about are when
it should run (server/workload.py), and what it uses it loads itself.

What does not count as somebody: a page's own polling, a photo frame left on,
a phone sending its photographs, the console (its pages need none of this).
"""
from __future__ import annotations

import gc
import logging
import threading
import time
from typing import Any, Callable

from .supervisor import Job, every, supervisor_of

log = logging.getLogger(__name__)

__all__ = ["Rest", "AFTER", "FULL", "READY", "RESTING"]

FULL, READY, RESTING = "full", "ready", "resting"

#: Nobody for this long, and what only serves people is let go of.
AFTER = 30 * 60.0
#: How often that is looked at.
LOOK_EVERY = 60.0


class Rest:
    """Lets go of what serves people while there are none, and fetches it back."""

    JOB = "ninaivu-rest"

    def __init__(self, wake: Callable[[], Any], *, busy: Callable[[], bool] = lambda: False,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.supervisor: Any = None
        self._wake = wake
        self._busy = busy
        self._clock = clock
        self._lock = threading.Lock()
        #: Held while memory is let go of or fetched back, so that somebody
        #: arriving in the middle of the one is followed by the other.
        self._moving = threading.Lock()
        self._used_at = clock()
        self._resting = False
        self._since = time.time()

    def start(self) -> None:
        supervisor_of(self).add(Job(self.JOB, self.look, every(LOOK_EVERY), log=log,
                                    failure="could not let go of unused memory"))

    # -- somebody is here --------------------------------------------------------

    def used(self) -> None:
        """Somebody asked the family app for something. Called on every such
        request, so it only notes the time, unless Ninaivu was at rest."""
        self._used_at = self._clock()
        if not self._resting:
            return
        with self._lock:
            if not self._resting:
                return                               # another request was first
            self._resting, self._since = False, time.time()
        threading.Thread(target=self._fetch_back, name="ninaivu-wake", daemon=True).start()

    def _fetch_back(self) -> None:
        from . import quiet                                  # noqa: PLC0415
        # Once the letting go is over, and between the pages being asked for
        # rather than under them (server/quiet.py).
        with self._moving:
            quiet.later(self._wake)

    # -- nobody is ------------------------------------------------------------------

    def look(self) -> bool:
        """One look. True when Ninaivu went to rest on this one."""
        with self._moving:
            with self._lock:
                if self._resting or self._clock() - self._used_at < AFTER:
                    return False
                self._resting, self._since = True, time.time()
            self.let_go()
        log.info("at rest: nobody has used Ninaivu for %d minutes, so the memory it kept "
                 "ready for them has gone back to the computer", AFTER // 60)
        return True

    @staticmethod
    def let_go() -> None:
        """Give back what only serves people and is quick to fetch again. The
        answers worked out before (db.cached_aggregate) stay: they are small,
        and some took seconds."""
        from ..runtime import apple                          # noqa: PLC0415
        from ..storage import db                             # noqa: PLC0415
        db.release_vectors()
        apple.end_idle()
        gc.collect()

    # -- what the console shows -----------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        resting = self._resting
        try:
            busy = bool(self._busy())
        except Exception:                                    # noqa: BLE001
            busy = False
        return {"gear": FULL if busy else RESTING if resting else READY,
                "resting": resting, "since": self._since, "after_minutes": round(AFTER / 60)}
