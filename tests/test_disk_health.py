"""Reading what macOS already knows about failing drives.

Every case feeds the watcher a stand-in for what macOS reports: the drives
with their own SMART record, the volumes on them, and the reads and writes the
kernel logged as failed. Nothing here touches a real drive.
"""

import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from ninaivu.storage import db, disk_health
from ninaivu.storage.disk_health import CRITICAL, DiskWatch, WARNING

NOW = 1_797_000_000.0
TB = 1024 ** 4

HEALTHY = {"MEDIA_ERRORS_0": 0, "AVAILABLE_SPARE": 100, "AVAILABLE_SPARE_THRESHOLD": 10,
           "PERCENTAGE_USED": 1}


def disk(number, name, key, smart="Verified", **counts):
    return {"disk": number, "id": key, "name": name, "size": 4 * TB, "bus": "USB",
            "smart": smart, "counts": {**HEALTHY, **counts}}


def volume(number, mount, free=2 * TB, size=4 * TB):
    return {"disk": number, "mount": mount, "free": free, "size": size,
            "name": "Macintosh HD" if mount == "/" else mount.rsplit("/", 1)[1]}


def failed(number, at, message="I/O error."):
    return {"disk": number, "at": at, "message": f"{number}s1: {message} {at}"}


class Mac:
    """What the probe would have returned. Tests change it between looks."""

    def __init__(self):
        self.disks = [disk("disk0", "Apple SSD", "own"), disk("disk7", "Library SSD", "lib"),
                      disk("disk9", "Backup HD", "bak", smart="Not Supported")]
        self.volumes = [volume("disk0", "/"), volume("disk7", "/Volumes/Library"),
                        volume("disk9", "/Volumes/Backup")]
        self.events = []
        self.asked = []

    def __call__(self, since):
        self.asked.append(since)
        return {"disks": list(self.disks), "volumes": list(self.volumes),
                "events": list(self.events)}


@pytest.fixture()
def world(tmp_path):
    path = tmp_path / "index.db"
    db.init_db(path)
    clock = SimpleNamespace(now=NOW)
    mac = Mac()
    told = []
    cfg = SimpleNamespace(roots=["/Volumes/Library/Photos"], state_dir="/Users/x/.ninaivu",
                          mirror_enabled=True, mirror_dir="/Volumes/Backup/copy")
    watch = DiskWatch(cfg, lambda: db.connect(path), probe=mac,
                      notify=lambda *a: told.append(a), clock=lambda: clock.now)
    return watch, mac, clock, told


def drive(report, name):
    return next(d for d in report["drives"] if d["name"] == name)


# -- what a drive says about itself -------------------------------------------

@pytest.mark.parametrize("change, kind, severity", [
    ({"smart": "Failing"}, "failing", CRITICAL),
    ({"MEDIA_ERRORS_0": 3}, "media_errors", CRITICAL),
    ({"AVAILABLE_SPARE": 4}, "spare_low", CRITICAL),
    ({"PERCENTAGE_USED": 96}, "worn", WARNING),
])
def test_what_a_drive_says_is_wrong_with_it(world, change, kind, severity):
    watch, mac, _, _ = world
    mac.disks[1] = disk("disk7", "Library SSD", "lib", **change)
    found = drive(watch.check(), "Library SSD")
    assert [p["kind"] for p in found["problems"]] == [kind]
    assert found["status"] == severity and found["problems"][0]["advice"]


def test_healthy_drives_say_so_and_what_they_are_for(world):
    watch, _, _, told = world
    report = watch.check()
    assert report["supported"] and report["worst"] == "ok" and told == []
    assert drive(report, "Library SSD")["used_for"] == ["library"]
    assert drive(report, "Backup HD")["used_for"] == ["second copy"]
    assert drive(report, "Apple SSD")["used_for"] == ["Ninaivu's own records"]
    # A drive whose box keeps its record to itself is not called healthy by it.
    assert drive(report, "Library SSD")["tells"] and not drive(report, "Backup HD")["tells"]


def test_a_library_drive_that_is_away_is_not_taken_for_the_macs_own(world):
    watch, mac, _, _ = world
    mac.volumes = [volume("disk0", "/")]
    assert drive(watch.check(), "Apple SSD")["used_for"] == ["Ninaivu's own records"]


def test_only_a_drive_ninaivu_uses_is_called_nearly_full(world):
    watch, mac, _, _ = world
    mac.volumes[1] = volume("disk7", "/Volumes/Library", free=TB // 100)
    mac.volumes.append(volume("disk9", "/Volumes/Other", free=0))
    report = watch.check()
    assert drive(report, "Library SSD")["problems"][0]["kind"] == "low_space"
    assert drive(report, "Backup HD")["status"] == "ok"


# -- failed reads and writes ----------------------------------------------------

def test_a_few_failed_reads_are_worth_watching_and_many_are_not_a_cable(world):
    watch, mac, clock, told = world
    mac.events = [failed("disk7", NOW - n) for n in range(3)]
    found = drive(watch.check(), "Library SSD")
    assert found["status"] == WARNING and found["problems"][0]["count"] == 3 and told == []
    clock.now += 600
    mac.events = [failed("disk7", clock.now - n) for n in range(30)]
    assert drive(watch.check(), "Library SSD")["status"] == CRITICAL
    assert len(told) == 1 and told[0][0] == "disk_health"


def test_the_same_error_read_twice_is_counted_once(world):
    watch, mac, clock, _ = world
    mac.events = [failed("disk7", NOW - 5)]
    watch.check()
    clock.now += 60
    assert drive(watch.check(), "Library SSD")["problems"][0]["count"] == 1


def test_an_error_stays_with_its_drive_when_the_numbers_change(world):
    watch, mac, clock, _ = world
    mac.events = [failed("disk9", NOW - 5)]
    watch.check()
    clock.now += 600
    mac.events = []
    mac.disks = [mac.disks[0], disk("disk9", "Library SSD", "lib")]     # another drive's number now
    mac.volumes = [volume("disk0", "/"), volume("disk9", "/Volumes/Library")]
    report = watch.check()
    assert drive(report, "Library SSD")["status"] == "ok"
    backup = drive(report, "Backup HD")
    assert not backup["connected"] and backup["names"] == ["Backup"]


def test_errors_of_a_drive_that_dropped_off_are_filed_under_it(world):
    watch, mac, clock, _ = world
    watch.check()
    clock.now += 600
    del mac.disks[2], mac.volumes[2]
    mac.events = [failed("disk9", clock.now - 5), failed("disk22", clock.now - 5)]
    report = watch.check()
    assert drive(report, "Backup HD")["problems"][0]["count"] == 1
    assert len(report["drives"]) == 3, "a disk image's error is nobody's"


def test_the_first_look_goes_back_an_hour_and_later_ones_to_the_last(world):
    watch, mac, clock, _ = world
    watch.check()
    clock.now += 600
    watch.check()
    assert mac.asked == [3600.0, 720.0]


# -- telling somebody -------------------------------------------------------------

def test_a_failing_drive_is_told_once_and_again_only_when_it_is_worse(world):
    watch, mac, clock, told = world
    mac.disks[1] = disk("disk7", "Library SSD", "lib", MEDIA_ERRORS_0=2)
    for _ in range(3):
        watch.check()
        clock.now += 2 * 24 * 3600
    assert len(told) == 1
    event, summary, detail = told[0]
    assert event == "disk_health" and summary == "Library SSD may be failing"
    assert "library" in detail and "Copy anything irreplaceable" in detail
    assert "/Volumes" not in detail, "a notice never says where files are"
    mac.disks[1] = disk("disk7", "Library SSD", "lib", MEDIA_ERRORS_0=9)
    watch.check()
    watch.check()
    assert len(told) == 2


# -- asking macOS -------------------------------------------------------------------

def test_macos_answers_are_read(monkeypatch):
    """The shapes ``diskutil``, ``mount`` and ``log`` really answer with, an
    external APFS drive's: its volume is on a made-up disk of its own."""
    import plistlib
    answers = {
        ("list",): {"AllDisksAndPartitions": [{"DeviceIdentifier": "disk7", "Partitions": [
            {"DeviceIdentifier": "disk7s1", "DiskUUID": "FE4A", "Size": 4000}]}]},
        ("info",): {"MediaName": "Extreme 55AE", "Size": 4000, "BusProtocol": "USB",
                    "SMARTStatus": "Verified",
                    "SMARTDeviceSpecificKeysMayVaryNotGuaranteed": {"MEDIA_ERRORS_0": 0}},
        ("apfs",): {"Containers": [{"ContainerReference": "disk8", "PhysicalStores": [
            {"DeviceIdentifier": "disk7s1"}]}]}}
    lines = [json.dumps({"timestamp": "2026-12-21 10:00:00.000000-0600",
                         "eventMessage": "disk8s1: I/O error."}),
             json.dumps({"count": 1, "finished": 1})]

    def run(command, **_):
        if command[0].endswith("diskutil"):
            return SimpleNamespace(stdout=plistlib.dumps(answers[(command[1],)]), returncode=0)
        if command[0].endswith("mount"):
            return SimpleNamespace(stdout="/dev/disk8s1 on /Volumes/My Photos (x) (apfs, local)\n"
                                          "//me@nas/N300 on /Volumes/N300 (smbfs)\n", returncode=0)
        return SimpleNamespace(stdout="\n".join(lines), returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(disk_health.sys, "platform", "darwin")
    monkeypatch.setattr(disk_health.shutil, "disk_usage",
                        lambda path: SimpleNamespace(free=1000, total=4000))
    found = disk_health.read_mac(600)
    assert [(d["disk"], d["id"], d["name"]) for d in found["disks"]] == [
        ("disk7", "FE4A", "Extreme 55AE")]
    assert [(v["disk"], v["mount"]) for v in found["volumes"]] == [("disk7", "/Volumes/My Photos (x)")]
    assert [e["disk"] for e in found["events"]] == ["disk7"]


def test_off_a_mac_it_says_it_cannot_see_rather_than_all_is_well(tmp_path):
    db.init_db(tmp_path / "i.db")
    watch = DiskWatch(SimpleNamespace(roots=[], state_dir=""),
                      lambda: db.connect(tmp_path / "i.db"), probe=lambda since: None)
    report = watch.check()
    assert report["supported"] is False and report["drives"] == []


def test_a_probe_that_fails_is_reported_not_raised(world):
    watch, _, _, _ = world

    def broken(since):
        raise RuntimeError("diskutil did not answer")

    watch._probe = broken
    assert "diskutil" in watch.check()["error"]


# -- the console ------------------------------------------------------------------------

def test_the_console_shows_and_checks_the_drives(app, people):
    from conftest import ADMIN, FAMILY, login

    services = app.config["MV_SERVICES"]
    mac = Mac()
    mac.disks[2] = disk("disk9", "Backup HD", "bak", smart="Failing")
    services.disks._probe = mac
    admin = login(app.test_client(), *ADMIN)
    report = admin.post("/api/admin/disks/check").get_json()
    assert drive(report, "Backup HD")["status"] == CRITICAL
    assert admin.get("/api/admin/disks").get_json()["checked_at"] <= time.time()
    family = login(app.test_client(), *FAMILY)
    assert family.get("/api/admin/disks").status_code in (401, 403, 404)
