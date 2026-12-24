"""What Ninaivu's widgets on the Mac's desktop show.

Ninaivu.app carries two widgets (installers/macos/ninaivu_widgets.swift): "On
this day", a photograph from this day in an earlier year, and "Is everything
safe?", the week's health (server/health_week.py) in a line. macOS runs a
widget in a sandbox that can read neither the library nor the state folder,
so the server writes what they show into one folder of the Mac account's own,
``~/Library/Application Support/Ninaivu/Widgets``: ``widgets.json`` and up to
:data:`MOST` pictures the size of a thumbnail. A widget reads that folder and
nothing else, and nothing is sent anywhere.

The desktop is the Mac account's, not a family profile's, so only a
photograph everybody in the house may see is ever copied there, the rule
Spotlight follows (runtime/spotlight.py). One hidden, made private or deleted
is gone from the folder at the next look, :data:`EVERY` seconds at most.

Without an app that has the widgets (run from a checkout, or built without a
Swift compiler), and with ``mac_widgets`` off, nothing is kept there. There is
one folder for every Ninaivu on the Mac, so ``widgets.json`` says which one
wrote it, and only that one empties it: a second copy with the widgets off
(a test's, a portable folder's) leaves the family's alone.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

#: Seconds between two looks: a new day, or a photograph hidden since.
EVERY = 15 * 60.0
#: Pictures kept for the day: the widget shows a different one each hour.
MOST = 12
#: The file the widgets read.
NAME = "widgets.json"
#: Where they are kept, for a test; the widget itself knows only the one place.
SWITCH = "NINAIVU_WIDGETS_DIR"


def folder() -> Path:
    named = os.environ.get(SWITCH, "").strip()
    return Path(named) if named else (
        Path.home() / "Library" / "Application Support" / "Ninaivu" / "Widgets")


def _owner(cfg: Any) -> str:
    """Which Ninaivu *cfg* is, told from the others on this Mac by its state
    folder, without naming that folder."""
    return hashlib.sha256(str(cfg.state_dir).encode("utf-8")).hexdigest()[:16]


def app() -> Path | None:
    """Ninaivu.app's executable, when that app has the widgets in it."""
    if sys.platform != "darwin":
        return None
    from .spotlight import app_executable                       # noqa: PLC0415
    executable = app_executable()
    if executable is None:
        return None
    inside = executable.parent.parent / "PlugIns" / "NinaivuWidgets.appex"
    return executable if inside.is_dir() else None


def _photographs(cfg: Any, conn: sqlite3.Connection) -> list[tuple[dict[str, Any], bytes]]:
    """Today's photographs from earlier years with their pictures, the best
    first and at most :data:`MOST`."""
    from ..storage import db                                    # noqa: PLC0415
    from ..utils.digest import thumbnail_bytes                  # noqa: PLC0415
    from .spotlight import _SHOWN                               # noqa: PLC0415

    today = time.localtime()
    found = []
    for item in db.candidates_for_the_day(conn, cfg.library_roots,
                                          month=today.tm_mon, day=today.tm_mday):
        if len(found) >= MOST:
            break
        if conn.execute(f"SELECT 1 FROM assets WHERE id=? AND {_SHOWN}",
                        (int(item["id"]),)).fetchone() is None:
            continue
        picture = thumbnail_bytes(cfg, item)
        if picture:
            found.append((item, picture))
    return found


def _words(item: dict[str, Any]) -> tuple[str, str]:
    """The line on the photograph, and the smaller one under it."""
    year = str(item.get("year") or "")
    title = "On this day"
    if year.isdigit():
        behind = time.localtime().tm_year - int(year)
        title = "A year ago today" if behind == 1 else f"{behind} years ago today"
    place = str(item.get("city") or item.get("country") or "")
    return title, " · ".join(part for part in (place, year) if part)


def _health(report: dict[str, Any] | None) -> dict[str, Any] | None:
    """The week's verdict and each part's: no names, paths or numbers of
    files, which are the console's to show."""
    current = (report or {}).get("current")
    if not current:
        return None
    return {"verdict": current["verdict"], "headline": current["headline"],
            "parts": [{"title": str(part["title"]), "status": part["status"]}
                      for part in current["parts"]]}


def write(cfg: Any, conn: sqlite3.Connection, report: dict[str, Any] | None) -> bool:
    """Bring the folder up to date. True when what the widgets show changed."""
    where = folder()
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    where.chmod(0o700)
    photos = []
    for item, picture in _photographs(cfg, conn):
        title, line = _words(item)
        # The picture's own name changes with it, so one turned or edited
        # since is never shown as it was.
        name = f"{int(item['id'])}-{zlib.crc32(picture):08x}.jpg"
        if not (where / name).is_file():
            _replace(where / name, picture)
        photos.append({"file": name, "id": int(item["id"]), "title": title, "line": line})
    shows = {"day": time.strftime("%Y-%m-%d"), "photos": photos, "health": _health(report)}
    before = _read(where / NAME)
    _replace(where / NAME, json.dumps({**shows, "made": time.time(), "owner": _owner(cfg)},
                                      ensure_ascii=False).encode("utf-8"))
    # Only once nothing names them any more.
    keep = {photo["file"] for photo in photos} | {NAME}
    for old in where.iterdir():
        if old.is_file() and old.name not in keep:
            old.unlink(missing_ok=True)
    return any(before.get(key) != value for key, value in shows.items())


def _read(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _replace(path: Path, data: bytes) -> None:
    partial = path.with_name(path.name + ".partial")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
    os.replace(partial, path)


def clear(cfg: Any) -> bool:
    """Take out again what this Ninaivu put there. True when there was
    something."""
    where = folder()
    if _read(where / NAME).get("owner") != _owner(cfg):
        return False
    had = False
    for old in where.iterdir():
        if old.is_file():
            old.unlink(missing_ok=True)
            had = True
    return had


def _show_again(executable: Path) -> None:
    """Ask macOS to draw the widgets anew: only their own app may."""
    try:
        done = subprocess.run([str(executable), "--widgets"], capture_output=True,
                              text=True, timeout=60, check=False)
        if done.returncode:
            log.info("the widgets were not drawn again: %s", done.stderr.strip()[:200])
    except (OSError, subprocess.SubprocessError) as exc:
        log.info("the widgets were not drawn again: %s", exc)


class WidgetKeeper:
    """Keeps the folder up to date while Ninaivu runs."""

    JOB = "mac-widgets"

    def __init__(self, cfg: Any, connect: Callable[[], sqlite3.Connection],
                 report: Callable[[], dict[str, Any]]) -> None:
        self.cfg = cfg
        self._connect = connect
        self._report = report
        #: The supervisor its loop runs on; Ninaivu gives it its own.
        self.supervisor = None

    def start(self) -> None:
        if sys.platform != "darwin":
            return
        from ..server.supervisor import Job, every, supervisor_of  # noqa: PLC0415
        supervisor_of(self).add(Job(self.JOB, self.tick, every(EVERY, first=45), log=log,
                                    failure="could not write what the Mac's widgets show"))

    def stop(self, timeout: float = 5.0) -> None:
        from ..server.supervisor import supervisor_of            # noqa: PLC0415
        supervisor_of(self).stop_job(self.JOB, timeout)

    def tick(self) -> bool:
        """One look. True when the widgets were asked to draw again."""
        executable = app()
        if executable is None:
            return False
        if getattr(self.cfg, "mac_widgets", True):
            changed = write(self.cfg, self._connect(), self._report())
        else:
            changed = clear(self.cfg)
        if changed:
            _show_again(executable)
        return changed
