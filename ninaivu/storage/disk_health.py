"""Noticing a drive that is failing, before it takes the photographs with it.

A drive rarely dies without saying so first. It counts the reads it could not
correct and how much of itself is worn out (its SMART record), and macOS
writes down every read or write that failed. All of it is there to be read,
and nobody reads it: the first a household hears is the day the drive does not
come up.

This reads it. Every few minutes it asks macOS three things, none of which
need an administrator: what each drive attached to this Mac says about itself
(``diskutil``), how full its volumes are, and which reads and writes the
system has logged as failed since the last look (``log show``). It keeps a
week of those errors, and says so: on the console, in the problem list, and by
notification for a drive that looks like it is failing.

**Which drive.** macOS numbers drives afresh every time one is plugged in
("disk7"), so nothing is filed by number. A drive is known by the identifier
in its own partition table, which stays with it. An error is filed under the
drive that held the number when it was read; the first look goes back only an
hour, because further back the number may have been another drive's.

**What it does not do.** It never runs anything that writes to a disk or could
stress a failing one: no self-tests, no reads of the disk itself. A drive in a
box that does not pass its SMART record on is shown as not saying, rather than
as healthy. A network share is a disk in another computer, and only that
computer can say how it is.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from typing import Any, Callable

log = logging.getLogger(__name__)

__all__ = ["DiskWatch", "judge", "read_mac", "CRITICAL", "WARNING"]

CRITICAL = "critical"
WARNING = "warning"

#: How far back the report looks, and how long events are kept.
WINDOW = 7 * 24 * 3600
KEEP = 30 * 24 * 3600

#: How often the watcher looks.
EVERY = 10 * 60

#: How far back the first look asks the system's log.
FIRST_LOOK = 3600.0

#: Failed reads and writes on one drive in a week before it counts as failing
#: rather than as a cable knocked once.
IO_ERRORS_CRITICAL = 20

#: A drive Ninaivu uses with less free than this is "nearly full".
LOW_FRACTION = 0.05
LOW_BYTES = 20 * 1024 ** 3

#: An SSD this worn (percent of the writing it was made for) is worth
#: replacing before it is worth worrying about.
WORN = 90

#: What to do about each kind of trouble, said once per drive.
ADVICE = {
    "failing": "Copy anything irreplaceable off it now, and replace it.",
    "media_errors": "It has lost data it was holding. Copy anything irreplaceable off it now, "
                    "and replace it.",
    "spare_low": "It has used up the spare room it repairs itself with. Copy anything "
                 "irreplaceable off it now, and replace it.",
    "worn": "It still works, but it has done nearly all the writing it was made for. "
            "Plan to replace it.",
    "io_errors": "Often the cable, the port or the box it is in, before the drive itself. Try "
                 "another cable and port, and make sure its contents are safe elsewhere.",
    "low_space": "Free up space or move the library to a larger drive.",
}

#: The kernel's line for a read or write that failed: "disk7s1: I/O error."
_IO_ERROR = re.compile(r"\b(disk\d+)(?:s\d+)*: (?:.*)I/O error", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS disk_events (
    record_id INTEGER PRIMARY KEY,
    at        REAL NOT NULL,
    provider  TEXT NOT NULL,
    event_id  INTEGER NOT NULL,
    kind      TEXT NOT NULL,
    severity  TEXT NOT NULL,
    drive     TEXT NOT NULL,
    label     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_disk_events_at ON disk_events(at);
CREATE TABLE IF NOT EXISTS disk_seen (
    drive    TEXT PRIMARY KEY,
    name     TEXT NOT NULL DEFAULT '',
    serial   TEXT NOT NULL DEFAULT '',
    bus      TEXT NOT NULL DEFAULT '',
    letters  TEXT NOT NULL DEFAULT '',
    seen_at  REAL NOT NULL DEFAULT 0
);
"""


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


# ---------------------------------------------------------------------------
# What macOS says
# ---------------------------------------------------------------------------

def _plist(*command: str) -> dict[str, Any]:
    done = subprocess.run(["/usr/sbin/diskutil", *command], capture_output=True,
                          timeout=60, check=False)
    try:
        found = plistlib.loads(done.stdout)
    except Exception as exc:                                    # noqa: BLE001
        raise RuntimeError(f"diskutil did not answer ({' '.join(command)})") from exc
    return found if isinstance(found, dict) else {}


def _logged(since: float) -> list[dict[str, Any]]:
    """The reads and writes macOS logged as failed in the last *since*
    seconds; none when this account may not read the system's log."""
    minutes = max(1, int(since // 60) + 1)
    try:
        done = subprocess.run(
            ["/usr/bin/log", "show", "--last", f"{minutes}m", "--style", "ndjson", "--predicate",
             'process == "kernel" AND eventMessage CONTAINS "I/O error"'],
            capture_output=True, text=True, timeout=180, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("the system's log could not be read: %s", exc)
        return []
    events = []
    for line in done.stdout.splitlines():
        try:
            row = json.loads(line)
            message = str(row["eventMessage"])
            at = datetime.strptime(str(row["timestamp"]), "%Y-%m-%d %H:%M:%S.%f%z").timestamp()
        except (KeyError, TypeError, ValueError):
            continue                             # the closing count, or a cut line
        found = _IO_ERROR.search(message)
        if found:
            events.append({"disk": found.group(1), "at": at, "message": message})
    return events


def read_mac(since: float) -> dict[str, Any] | None:
    """The drives attached to this Mac, the volumes on them and the errors
    logged in the last *since* seconds. None off a Mac."""
    if sys.platform != "darwin":
        return None
    disks: dict[str, dict[str, Any]] = {}
    holds: dict[str, str] = {}                   # a partition -> the drive it is on
    for whole in _plist("list", "-plist", "physical").get("AllDisksAndPartitions") or []:
        number = str(whole.get("DeviceIdentifier") or "")
        if not number:
            continue
        info = _plist("info", "-plist", number)
        parts = whole.get("Partitions") or []
        for part in parts:
            holds[str(part.get("DeviceIdentifier"))] = number
        # The largest partition's own identifier: the small ones beside it
        # are made alike on some drives.
        largest = max(parts, key=lambda p: int(p.get("Size") or 0), default={})
        name = " ".join(str(info.get("MediaName") or info.get("IORegistryEntryName") or "").split())
        disks[number] = {
            "disk": number, "id": str(largest.get("DiskUUID") or whole.get("VolumeUUID") or ""),
            "name": name or number, "size": int(info.get("Size") or 0),
            "bus": str(info.get("BusProtocol") or ""), "smart": str(info.get("SMARTStatus") or ""),
            "counts": info.get("SMARTDeviceSpecificKeysMayVaryNotGuaranteed") or {}}
    volumes = []
    synthesised: dict[str, str] = {}             # an APFS container -> the drive it is on
    for container in _plist("apfs", "list", "-plist").get("Containers") or []:
        for store in container.get("PhysicalStores") or []:
            drive = holds.get(str(store.get("DeviceIdentifier")))
            if drive:
                synthesised[str(container.get("ContainerReference"))] = drive
    for mount, device in _mounts():
        whole_disk = re.match(r"disk\d+", device)
        number = whole_disk.group(0) if whole_disk else ""
        number = synthesised.get(number, number)
        if number not in disks or mount == "/Volumes/Recovery":
            continue                             # a disk image, or the Mac's own spare system
        try:
            room = shutil.disk_usage(mount)
        except OSError:
            continue
        volumes.append({"disk": number, "mount": mount, "free": room.free, "size": room.total,
                        "name": "Macintosh HD" if mount == "/" else os.path.basename(mount)})
    events = [{**event, "disk": synthesised.get(event["disk"], event["disk"])}
              for event in _logged(since)]
    return {"disks": list(disks.values()), "volumes": volumes, "events": events}


def _mounts() -> list[tuple[str, str]]:
    """Each mounted disk a person would know: where it is, and its device."""
    out = []
    done = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=30, check=False)
    for line in done.stdout.splitlines():
        found = re.match(r"/dev/(\S+) on (.+) \([^()]*\)$", line)
        if found and (found.group(2) == "/" or found.group(2).startswith("/Volumes/")):
            out.append((found.group(2), found.group(1)))
    return out


def judge(disk: dict[str, Any]) -> list[dict[str, Any]]:
    """What a drive's own record says is wrong with it."""
    counts = disk.get("counts") or {}

    def number(name: str) -> int | None:
        try:
            return int(counts[name])
        except (KeyError, TypeError, ValueError):
            return None

    found = []

    def add(kind: str, severity: str, words: str, count: int = 1) -> None:
        found.append({"kind": kind, "severity": severity, "words": words, "count": count})

    if str(disk.get("smart") or "").strip().lower() == "failing":
        add("failing", CRITICAL, "the drive itself reports that it is failing")
    errors = number("MEDIA_ERRORS_0")
    if errors:
        add("media_errors", CRITICAL, "reads it could not correct", errors)
    spare, least = number("AVAILABLE_SPARE"), number("AVAILABLE_SPARE_THRESHOLD")
    if spare is not None and least is not None and spare < least:
        add("spare_low", CRITICAL, f"{spare}% of its spare room is left")
    used = number("PERCENTAGE_USED")
    if used is not None and used >= WORN:
        add("worn", WARNING, f"{used}% of the writing it was made for is done")
    return found


# ---------------------------------------------------------------------------
# Watching
# ---------------------------------------------------------------------------

class DiskWatch:
    """Looks every :data:`EVERY` seconds; files, keeps and reports."""

    def __init__(self, cfg, connect_db: Callable[[], sqlite3.Connection], *,
                 probe: Callable[[float], dict[str, Any] | None] = read_mac,
                 notify: Callable[[str, str, str], None] | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.cfg = cfg
        self._connect = connect_db
        self._probe = probe
        self._notify = notify
        self._clock = clock
        #: The supervisor its loop runs on; Ninaivu gives it its own.
        self.supervisor = None
        self._lock = threading.Lock()
        #: {"disk7": drive key} at the previous look.
        self._numbers: dict[str, str] = {}
        self._last_look = 0.0
        self.supported = False
        self.checked_at = 0.0
        self.error = ""
        self._disks: list[dict[str, Any]] = []
        self._volumes: list[dict[str, Any]] = []

    # -- lifecycle --------------------------------------------------------

    #: The thread it runs on, as before it moved to the supervisor.
    JOB = "ninaivu-disks"

    def start(self) -> None:
        # A minute in: start-up is busy, and nothing here is urgent to the
        # second. Then every EVERY seconds, kept by the supervisor
        # (server/supervisor.py); retry_most=0: a look that fails is tried
        # again at the next look, no sooner and no later.
        from ..server.supervisor import Job, every, supervisor_of  # noqa: PLC0415
        supervisor_of(self).add(Job(
            self.JOB, self.check, every(EVERY, first=60), log=log,
            failure="could not check the drives", retry_most=0,
            progress=lambda: {"checked_at": self.checked_at or None}))

    def stop(self, timeout: float = 5.0) -> None:
        from ..server.supervisor import supervisor_of            # noqa: PLC0415
        supervisor_of(self).stop_job(self.JOB, timeout)

    # -- one look -----------------------------------------------------------

    def check(self) -> dict[str, Any]:
        """Look now. Returns the report."""
        with self._lock:
            now = self._clock()
            since = (min(float(WINDOW), max(60.0, now - self._last_look + 120))
                     if self._last_look else FIRST_LOOK)
            try:
                data = self._probe(since)
            except Exception as exc:                        # noqa: BLE001
                # Said once, and again only when the reason changes: the
                # console shows the reason all the while.
                note = log.warning if str(exc) != self.error else log.debug
                note("could not check the drives: %s", exc)
                self.error = str(exc)
                return self.report()
            if data is None:
                self.supported = False
                self.checked_at = now
                return self.report()
            self.supported = True
            self.error = ""
            from . import db                                       # noqa: PLC0415
            conn = self._connect()
            init_schema(conn)
            self._disks = data.get("disks") or []
            self._volumes = data.get("volumes") or []
            with db._write_lock:                                    # noqa: SLF001
                numbers = self._remember_drives(conn, now)
                fresh = self._file_events(conn, data.get("events") or [], numbers)
                conn.execute("DELETE FROM disk_events WHERE at < ?", (now - KEEP,))
                conn.commit()
            self._numbers = numbers
            self._last_look = now
            self.checked_at = now
            report = self.report()
            self._speak(conn, report, fresh)
            return report

    def _remember_drives(self, conn, now) -> dict[str, str]:
        """Record who is who, and return {"disk7": drive key} as of now."""
        numbers: dict[str, str] = {}
        for disk in self._disks:
            key = _drive_key(disk)
            numbers[disk["disk"]] = key
            volumes = sorted(v["name"] for v in self._volumes if v["disk"] == disk["disk"])
            conn.execute(
                "INSERT INTO disk_seen(drive, name, serial, bus, letters, seen_at) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(drive) DO UPDATE SET "
                "name=excluded.name, bus=excluded.bus, letters=excluded.letters, "
                "seen_at=excluded.seen_at",
                (key, disk["name"], disk.get("id") or "", disk.get("bus") or "",
                 "\n".join(volumes), now))
        return numbers

    def _file_events(self, conn, events, numbers) -> list[dict[str, Any]]:
        """File each new failed read or write under the drive it happened on."""
        fresh = []
        for event in events:
            number, at = str(event["disk"]), float(event["at"])
            # A drive that has gone since is the one that had the number at
            # the last look: being unplugged is when these are logged.
            drive = numbers.get(number) or self._numbers.get(number)
            if drive is None:
                continue                          # a disk image, or one never seen
            record = int.from_bytes(hashlib.sha256(
                f"{at}|{event.get('message')}".encode()).digest()[:7], "big")
            cur = conn.execute(
                "INSERT OR IGNORE INTO disk_events(record_id, at, provider, event_id, "
                "kind, severity, drive) VALUES(?,?,'kernel',0,'io_errors',?,?)",
                (record, at, WARNING, drive))
            if cur.rowcount:
                fresh.append(drive)
        return fresh

    # -- what it adds up to ---------------------------------------------------

    def _uses(self) -> list[tuple[str, str]]:
        """The folders Ninaivu depends on, and what for."""
        places = [(str(root), "library") for root in getattr(self.cfg, "roots", []) or []]
        places.append((str(getattr(self.cfg, "state_dir", "") or ""), "Ninaivu's own records"))
        if getattr(self.cfg, "mirror_enabled", False):
            places.append((str(getattr(self.cfg, "mirror_dir", "") or ""), "second copy"))
        places.append((str(getattr(self.cfg, "backup_dir", "") or ""), "index backups"))
        try:
            from ..archive import database as archive_db          # noqa: PLC0415
            settings = archive_db.load_settings()
            places.append((str(settings.get("destination_dir") or ""), "archive"))
            for source in settings.get("source_dirs") or []:
                places.append((str(source.get("path") or ""), "archive source"))
        except Exception:                                          # noqa: BLE001
            log.debug("could not read the archive's drives", exc_info=True)
        return [(path, why) for path, why in places if path.startswith("/")]

    def used_drives(self) -> dict[str, list[str]]:
        """{where a volume is mounted: what Ninaivu uses it for}."""
        used: dict[str, list[str]] = {}
        mounts = sorted((v["mount"] for v in self._volumes), key=len, reverse=True)
        for path, why in self._uses():
            if path.startswith("/Volumes/"):
                # A drive that is not plugged in is not a folder on the Mac's own.
                mount = next((m for m in mounts if m != "/" and
                              (path == m or path.startswith(m + "/"))), None)
            else:
                mount = "/" if "/" in mounts else None
            if mount and why not in used.setdefault(mount, []):
                used[mount].append(why)
        return used

    def report(self) -> dict[str, Any]:
        conn = self._connect()
        init_schema(conn)
        now = self._clock()
        used = self.used_drives()
        seen = {r["drive"]: dict(r) for r in conn.execute("SELECT * FROM disk_seen")}
        logged = {r["drive"]: r for r in conn.execute(
            "SELECT drive, COUNT(*) AS n, MIN(at) AS first, MAX(at) AS last FROM disk_events "
            "WHERE at >= ? AND kind = 'io_errors' GROUP BY drive", (now - WINDOW,))}
        connected = {_drive_key(d): d for d in self._disks}
        drives = []
        for key in dict.fromkeys([*connected, *logged]):
            disk = connected.get(key)
            known = seen.get(key, {})
            volumes = [v for v in self._volumes if disk and v["disk"] == disk["disk"]]
            names = [v["name"] for v in volumes] or \
                [name for name in (known.get("letters") or "").split("\n") if name]
            found = [{**p, "first": now, "last": now} for p in judge(disk or {})]
            row = logged.get(key)
            if row is not None:
                found.append({"kind": "io_errors",
                              "severity": CRITICAL if row["n"] >= IO_ERRORS_CRITICAL else WARNING,
                              "words": "reads or writes that failed", "count": int(row["n"]),
                              "first": row["first"], "last": row["last"]})
            for volume in volumes:
                free, size = int(volume.get("free") or 0), int(volume.get("size") or 0)
                if volume["mount"] in used and size and \
                        (free < LOW_BYTES or free / size < LOW_FRACTION):
                    found.append({"kind": "low_space", "severity": WARNING,
                                  "words": f"{volume['name']} has {_size(free)} free of {_size(size)}",
                                  "count": 1, "first": now, "last": now})
            for problem in found:
                problem["advice"] = ADVICE.get(problem["kind"], "")
            status = (CRITICAL if any(p["severity"] == CRITICAL for p in found)
                      else WARNING if found else "ok")
            smart = str((disk or {}).get("smart") or "").strip().lower()
            drives.append({
                "key": key,
                "name": (disk or known).get("name") or "A drive that is no longer here",
                "bus": (disk or known).get("bus") or "",
                "connected": disk is not None,
                "names": sorted(names),
                #: Whether the drive passes its own record on at all.
                "tells": smart in ("verified", "failing"),
                "used_for": sorted({why for v in volumes for why in used.get(v["mount"], [])}),
                "volumes": [{"name": v["name"], "free": v.get("free"), "size": v.get("size")}
                            for v in volumes],
                "status": status,
                "problems": sorted(found, key=lambda p: (p["severity"] != CRITICAL, -p["count"])),
            })
        order = {CRITICAL: 0, WARNING: 1, "ok": 2}
        drives.sort(key=lambda d: (order[d["status"]], not d["used_for"], d["name"]))
        return {
            "supported": self.supported,
            "checked_at": self.checked_at or None,
            "error": self.error,
            "window_days": WINDOW // 86400,
            "drives": drives,
            "worst": drives[0]["status"] if drives else "ok",
        }

    # -- telling somebody ---------------------------------------------------------

    #: A drive is reported again only after this long, however much it logs.
    RETELL = 24 * 3600

    def _speak(self, conn, report, fresh) -> None:
        names = {d["key"]: d["name"] for d in report["drives"]}
        for drive in dict.fromkeys(fresh):
            log.warning("drive %s: %d new reads or writes that failed",
                        names.get(drive, drive), fresh.count(drive))
        if self._notify is None:
            return
        from . import db                                           # noqa: PLC0415
        try:
            told = json.loads(db.get_meta(conn, "disk_health_told", "{}") or "{}")
        except ValueError:
            told = {}
        now = self._clock()
        for drive in report["drives"]:
            before = told.get(drive["key"])
            if drive["status"] != CRITICAL:
                continue
            # What is wrong, without the numbers that only ever climb: a drive
            # that has said the same thing for a month is not news each day.
            wrong = sorted(p["kind"] for p in drive["problems"] if p["severity"] == CRITICAL)
            errors = sum(p["count"] for p in drive["problems"] if p["severity"] == CRITICAL)
            if isinstance(before, dict):
                same = before.get("wrong") == wrong and errors <= int(before.get("errors", 0))
                if same or now - float(before.get("at", 0)) < self.RETELL:
                    continue
            where = ", ".join(drive["names"]) or "no volume mounted"
            if not drive["connected"]:
                where = f"not connected; it held {where}" if drive["names"] else "not connected"
            uses = f" Ninaivu uses it for: {', '.join(drive['used_for'])}." \
                if drive["used_for"] else ""
            detail = (f"{drive['name']} ({where}): "
                      + "; ".join(f"{p['count']:,} {p['words']}" if p["count"] > 1
                                  else p["words"] for p in drive["problems"][:4])
                      + f".{uses} " + (drive["problems"][0].get("advice") or ""))
            try:
                self._notify("disk_health", f"{drive['name']} may be failing", detail)
            except Exception:                                    # noqa: BLE001
                log.debug("could not report a failing drive", exc_info=True)
            told[drive["key"]] = {"at": now, "wrong": wrong, "errors": errors}
        with db._write_lock:                                        # noqa: SLF001
            db.set_meta(conn, "disk_health_told", json.dumps(told))
            # set_meta leaves the transaction open, and on this thread's
            # connection an open write would block every other writer.
            conn.commit()


def _drive_key(disk: dict[str, Any]) -> str:
    return str(disk.get("id") or "") or f"{disk.get('name')}:{disk.get('size')}"


def _size(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"
