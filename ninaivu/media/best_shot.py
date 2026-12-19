"""Which frame of a burst is the best one, as Apple's Vision sees it.

A camera held down takes ten frames of one moment. Ninaivu shows the best of
them on top of the stack (features/stacks) and keeps it when "Keep only the
best" tidies the duplicates (``db.best_of``). Sharpness alone picked the
crispest frame even when the child in it had blinked. On the Spectrum
edition's Mac, Vision's aesthetics score (runtime/apple.py) judges each frame
the way the Photos app does — composition, exposure, a face turned away, a
blur where it matters — and ``best_of`` puts the best-judged frame on top,
with sharpness breaking a tie.

Only photographs with a near-identical frame beside them (``dup_group``) are
judged: a picture with nothing to be compared with has no best to be. A
judge's answer is kept in ``assets.looks`` and stamped :data:`VERSION`, so a
library is judged once. It runs in the background, after a scan has added
photographs and every :data:`EVERY` seconds, and gives way to the household
as every analysis pass does. Off a Mac, or without the helper, it does
nothing and the stacks are picked by sharpness, as they always were.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

#: Bump when the judging changes.
VERSION = 1
#: Seconds between looks for frames nobody woke this for.
EVERY = 1800.0
#: Frames judged between two looks at the household and the stop flag.
BATCH = 32

_OWED = ("dup_group IS NOT NULL AND trashed = 0 AND kind = 'picture' AND live_clip = 0 "
         "AND raw_twin = 0 AND thumb IS NOT NULL AND visibility < 2 AND looks_version < ?")


def available() -> bool:
    from ..runtime import apple                               # noqa: PLC0415
    return apple.wanted() and apple.can("looks")


def owed(conn: sqlite3.Connection, limit: int = BATCH) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return conn.execute(f"SELECT id, thumb FROM assets WHERE {_OWED} ORDER BY id DESC LIMIT ?",
                        (VERSION, limit)).fetchall()


def count_owed(conn: sqlite3.Connection) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM assets WHERE {_OWED}", (VERSION,)).fetchone()[0])


class BestShot:
    """Keeps every burst frame judged while Apple's Vision is here."""

    JOB = "ninaivu-best-shot"

    def __init__(self, cfg: Any, connect_db: Callable[[], sqlite3.Connection], *,
                 hold: Callable[[], str | None] | None = None, every: float = EVERY,
                 judge: Callable[[str], float | None] | None = None) -> None:
        self.cfg = cfg
        self._connect = connect_db
        self._hold = hold
        self._every = every
        self._judge = judge
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.supervisor = None
        self._state: dict[str, Any] = {"running": False, "done": 0, "owed": 0,
                                       "finished_at": 0.0}

    def _judge_one(self, path: str) -> float | None:
        if self._judge is not None:
            return self._judge(path)
        from ..runtime import apple                           # noqa: PLC0415
        return apple.looks(path)

    def keep(self) -> None:
        from ..server.supervisor import STOPPED, Job, every, supervisor_of  # noqa: PLC0415
        supervisor = supervisor_of(self)
        if supervisor.state(self.JOB) in (None, STOPPED):
            self._stop.clear()
        supervisor.add(Job(self.JOB, self._look, every(lambda: self._every, first=180), log=log,
                           failure="could not judge the burst frames", retry_most=0,
                           interrupt=self._stop.set,
                           progress=lambda: {"running": self._state["running"]}))

    def wake(self) -> None:
        from ..server.supervisor import supervisor_of            # noqa: PLC0415
        supervisor_of(self).request(self.JOB)

    def stop(self, join: bool = False) -> None:
        from ..server.supervisor import supervisor_of            # noqa: PLC0415
        self._stop.set()
        supervisor_of(self).stop_job(self.JOB, timeout=10 if join else 0)

    def _look(self) -> None:
        from ..utils import qos                               # noqa: PLC0415
        qos.background_work()
        if self._judge is not None or available():
            self.run()

    def _preview(self, thumb: str) -> Path:
        ext = "webp" if str(getattr(self.cfg, "thumb_format", "WEBP")).upper() == "WEBP" else "jpg"
        return Path(self.cfg.thumbs_dir) / f"{thumb}_{max(self.cfg.thumb_sizes)}.{ext}"

    def _waiting(self) -> bool:
        """Waits while the household needs the machine; False when stopped."""
        while self._hold is not None and not self._stop.is_set() and self._hold():
            self._stop.wait(5)
        return not self._stop.is_set()

    def run(self) -> dict[str, Any]:
        """Judge every frame owed. Returns the state at its end."""
        from ..storage import db                                  # noqa: PLC0415
        from ..features.stacks import storage as stacks            # noqa: PLC0415
        conn = self._connect()
        with self._lock:
            self._state.update(running=True, done=0, owed=count_owed(conn))
        judged = 0
        try:
            while self._waiting():
                rows = owed(conn)
                if not rows:
                    break
                # Judged first, written after in one short write: a write
                # held open while Vision looked kept the index locked, and
                # the descriptions' writes timed out behind it.
                scores = []
                for row in rows:
                    if self._stop.is_set():
                        break
                    scores.append((self._judge_one(str(self._preview(str(row["thumb"])))),
                                   VERSION, int(row["id"])))
                if scores:
                    with db._write_lock:                           # noqa: SLF001
                        conn.executemany(
                            "UPDATE assets SET looks = ?, looks_version = ? WHERE id = ?", scores)
                        conn.commit()
                judged += len(scores)
                with self._lock:
                    self._state["done"] = judged
        finally:
            if judged:
                # The stacks are built again with the judged frames on top.
                db.set_meta(conn, stacks.BUILT_KEY, "")
                conn.commit()
            with self._lock:
                self._state.update(running=False, finished_at=time.time(),
                                   owed=count_owed(conn))
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)
