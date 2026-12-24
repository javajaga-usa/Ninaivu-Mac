"""Describing every photograph in the background.

Every picture or video without a description, or with one from an older
model, is described from the gallery's preview, and what comes back is kept
with it (storage/descriptions.py), where the gallery's search reads it and the
item's route hands it to the viewer.

The on-device language model of Apple's Foundation Models framework writes
them (runtime/apple.py): it looks at the picture itself, needs no download,
and runs on the Neural Engine. Where Apple Intelligence is off or not there,
nothing is described, and descriptions already written stay and are searched.

When it runs: shortly after start-up, after a scan has finished adding
photographs (:meth:`Describer.wake`, from Services), and once every :data:`EVERY` seconds in case anything was
missed. Only with the on-device AI engine switched on (``ai_runtime``) and
Apple's model there; otherwise it does nothing and starts nothing. It is
analysis, so it gives way to the household as every analysis pass does
(server/workload.py), between batches.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..storage import descriptions
from ..words import said

log = logging.getLogger(__name__)

#: Seconds between looks for pictures nobody woke this for.
EVERY = 1800.0
#: Pictures described between looks at whether the household needs the Mac.
BATCH = 16
#: Pictures read from the index at a time.
PAGE = 200
#: What a description is stamped with; a higher number describes the library
#: again. Above anything Florence-2 wrote in earlier versions (11 and 12).
VERSION = 19
#: The most characters kept of one description.
MAX_CHARS = 600
#: The name Apple's on-device model's descriptions are kept under.
APPLE_MODEL = "apple-on-device"


def apple() -> bool:
    """Whether Apple's on-device model describes the pictures here."""
    from . import apple as apple_ai                            # noqa: PLC0415
    return apple_ai.wanted() and apple_ai.can("describe")


def version() -> int:
    """What a description written now is stamped with; 0 when none can be."""
    return VERSION if apple() else 0


def model_in_use() -> str | None:
    return APPLE_MODEL if apple() else None


describe_version = version


def ready() -> str | None:
    """Why pictures cannot be described on this computer, or None."""
    if apple():
        return None
    return said("Apple Intelligence is not available on this Mac (System Settings, Apple Intelligence & Siri)")


class Describer:
    """Keeps every photograph's description up to date while the engine is on."""

    def __init__(self, cfg: Any, connect_db: Callable[[], sqlite3.Connection], *,
                 hold: Callable[[], str | None] | None = None,
                 every: float = EVERY) -> None:
        self.cfg = cfg
        self._connect = connect_db
        self._hold = hold
        self._every = every
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        #: The supervisor its loop runs on; Ninaivu gives it its own.
        self.supervisor = None
        self._state: dict[str, Any] = {"running": False, "done": 0, "failed": 0,
                                       "owed": 0, "earlier": 0, "message": "", "seconds": 0.0,
                                       "finished_at": 0.0}

    @property
    def enabled(self) -> bool:
        from ..server import features                      # noqa: PLC0415
        return features.on(self.cfg, "ai_runtime") and \
            bool(getattr(self.cfg, "describe_photos", True))

    @property
    def running(self) -> bool:
        return bool(self._state["running"])

    #: The thread it runs on, as before it moved to the supervisor.
    JOB = "ninaivu-descriptions"

    def keep(self) -> None:
        """Start the background thread (once); it does nothing while off."""
        # A first look a while after start-up, out of the way of the scan.
        # Then every self._every seconds, or at once when woken, kept by the
        # supervisor (server/supervisor.py); retry_most=0: a pass that fails is
        # tried again at the next, as before. A stop cuts a pass short by the
        # flag it watches.
        from ..server.supervisor import STOPPED, Job, every, supervisor_of  # noqa: PLC0415
        supervisor = supervisor_of(self)
        if supervisor.state(self.JOB) in (None, STOPPED):
            self._stop.clear()
        if supervisor.add(Job(
                self.JOB, self._look, every(lambda: self._every, first=120), log=log,
                failure="could not describe the photographs", retry_most=0, interrupt=self._stop.set,
                progress=lambda: {"running": self.running})) and self._wake.is_set():
            supervisor.request(self.JOB)            # woken before it was kept

    def wake(self) -> None:
        """Look for pictures to describe now, not at the next half hour."""
        from ..server.supervisor import supervisor_of            # noqa: PLC0415
        self._wake.set()
        supervisor_of(self).request(self.JOB)

    def stop(self, join: bool = False) -> None:
        from ..server.supervisor import supervisor_of            # noqa: PLC0415
        self._stop.set()
        supervisor_of(self).stop_job(self.JOB, timeout=10 if join else 0)

    def _look(self) -> None:
        self._wake.clear()
        from ..utils import qos                               # noqa: PLC0415
        qos.background_work()
        if self.enabled:
            self.run()

    def _say(self, **values: Any) -> None:
        with self._lock:
            self._state.update(values)

    def _wait_for_the_household(self) -> bool:
        """False when stopped while waiting."""
        waited = False
        while self._hold is not None and not self._stop.is_set():
            reason = self._hold()
            if not reason:
                break
            waited = True
            self._say(message=f"Waiting: {reason}")
            self._stop.wait(5)
        if waited:
            self._say(message="")
        return not self._stop.is_set()

    def _preview(self, thumb: str) -> Path:
        ext = "webp" if str(getattr(self.cfg, "thumb_format", "WEBP")).upper() == "WEBP" else "jpg"
        return Path(self.cfg.thumbs_dir) / f"{thumb}_{max(self.cfg.thumb_sizes)}.{ext}"

    def run(self) -> dict[str, Any]:
        """One pass over every picture owed. Returns the state at its end."""
        why_not = ready()
        if why_not:
            self._say(message=why_not, owed=0)
            return self.status()
        version = describe_version()
        conn = self._connect()
        owed = descriptions.count_owed(conn, version)
        # Described before this pass (before a restart, too): counted as
        # done, so the console carries on from there rather than from 0.
        earlier = max(0, descriptions.count_describable(conn) - owed)
        self._say(running=True, done=0, failed=0, message="", seconds=0.0,
                  owed=owed, earlier=earlier)
        try:
            self._pass(conn, version)
        finally:
            self._say(running=False, finished_at=time.time(),
                      owed=descriptions.count_owed(conn, version))
        return self.status()

    def _pass(self, conn: sqlite3.Connection, version: int) -> None:
        """Every picture owed, a page at a time, newest first. A picture that
        fails is tried again on the next pass, not this one."""
        before: tuple[str, int] | None = None
        while not self._stop.is_set() and self.enabled:
            page = descriptions.owed(conn, version, limit=PAGE, before=before)
            if not page:
                return
            before = (str(page[-1]["date_key"]), int(page[-1]["id"]))
            for at in range(0, len(page), BATCH):
                if not self._wait_for_the_household() or not self.enabled:
                    return
                if not self._batch(conn, page[at:at + BATCH], version):
                    return

    def _batch(self, conn: sqlite3.Connection, rows: list[Any], version: int) -> bool:
        """Describe one batch. False when the pass should end."""
        found = []
        for row in rows:
            path = self._preview(str(row["thumb"]))
            if path.is_file():
                found.append((int(row["id"]), path))
            else:
                descriptions.fail(conn, int(row["id"]), version, "the preview is not there")
                self._say(failed=self._state["failed"] + 1)
        if not found:
            return True
        # One picture at a time: the model takes one per session.
        from . import apple as apple_ai                            # noqa: PLC0415
        started = time.monotonic()
        done = failed = 0
        for asset_id, path in found:
            if self._stop.is_set():
                return False
            text = apple_ai.describe(path)
            if text:
                done += descriptions.store(conn, asset_id, text[:MAX_CHARS],
                                           model=APPLE_MODEL, version=version)
            else:
                descriptions.fail(conn, asset_id, version, "the on-device model wrote nothing")
                failed += 1
        self._say(done=self._state["done"] + done, failed=self._state["failed"] + failed,
                  seconds=self._state["seconds"] + time.monotonic() - started,
                  owed=max(0, self._state["owed"] - len(found)))
        return True

    def status(self) -> dict[str, Any]:
        with self._lock:
            state = dict(self._state)
        state["enabled"] = self.enabled
        done = int(state.get("done") or 0) + int(state.get("failed") or 0)
        state["per_picture"] = round(state["seconds"] / done, 2) if done else None
        return state
