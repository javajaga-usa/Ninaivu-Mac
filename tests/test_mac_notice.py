"""Notices in the Mac's own Notification Centre: on without setting anything
up, and never on the screen of whoever runs the tests."""

import plistlib
from types import SimpleNamespace

import pytest

from conftest import ADMIN, login
from ninaivu.runtime import mac_notice, spotlight
from ninaivu.storage.backup import BackupKeeper
from ninaivu.utils import notify


@pytest.fixture()
def screen(monkeypatch):
    """A Mac that records the commands it was given; ``codes`` is how each ends."""
    ran = []
    codes = []

    def run(command, **_):
        ran.append(command)
        return SimpleNamespace(returncode=codes.pop(0) if codes else 0, stdout="", stderr="no")

    monkeypatch.setenv(mac_notice.SWITCH, "1")
    monkeypatch.setattr(mac_notice.sys, "platform", "darwin")
    monkeypatch.setattr(mac_notice.subprocess, "run", run)
    monkeypatch.setattr(spotlight, "app_executable", lambda: None)
    return SimpleNamespace(ran=ran, codes=codes)


def app(tmp_path, monkeypatch, **info):
    executable = tmp_path / "Ninaivu.app" / "Contents" / "MacOS" / "ninaivu"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"")
    (executable.parent.parent / "Info.plist").write_bytes(plistlib.dumps(info))
    monkeypatch.setattr(spotlight, "app_executable", lambda: executable)
    return str(executable)


def test_a_default_install_tells_the_mac_and_nobody_else(screen):
    from ninaivu.server.config import Config
    notifier = notify.from_config(Config())
    assert notifier.configured and not notifier.webhook_url and not notifier.smtp_host
    result = notifier.send("disk_health", 'A "drive" may be failing', "Copy it; $(now)")
    assert result["sent"] and result["mac"] == "ok"
    # Handed over as arguments, so nothing in a drive's name is run.
    assert screen.ran[0][-2:] == ['Ninaivu: A "drive" may be failing', "Copy it; $(now)"]
    assert notifier.send("disk_health", "again")["reason"] == "already reported recently"


def test_turned_off_it_shows_nothing(screen):
    from ninaivu.server.config import Config
    cfg = Config()
    cfg.notify_mac = False
    assert notify.from_config(cfg).configured is False
    assert screen.ran == []


def test_the_app_shows_its_own_and_osascript_when_it_may_not(screen, tmp_path, monkeypatch):
    executable = app(tmp_path, monkeypatch, NinaivuNotices=True)
    assert mac_notice.show("t", "d") == "ok"
    assert screen.ran == [[executable, "--notify", "t", "d"]]
    screen.ran.clear()
    screen.codes[:] = [1, 0]
    assert mac_notice.show("t", "d") == "ok"
    assert [command[0] for command in screen.ran] == [executable, "/usr/bin/osascript"]


def test_an_older_app_is_never_asked(screen, tmp_path, monkeypatch):
    """It would take --notify for its launcher's, and open the Control Panel."""
    app(tmp_path, monkeypatch)
    mac_notice.show("t", "d")
    assert [command[0] for command in screen.ran] == ["/usr/bin/osascript"]


def test_a_mac_that_shows_nothing_is_a_failure_to_try_again(screen):
    screen.codes[:] = [1]
    notifier = notify.Notifier(mac=True, later=lambda delay, work: None)
    assert notifier.send("second_copy", "x")["sent"] is False


def test_the_console_turns_it_off_and_on(app, people):
    admin = login(app.test_client(), *ADMIN)
    assert admin.get("/api/admin/notifications").get_json()["form"]["mac"] is True
    admin.post("/api/admin/notifications", json={"mac": False, "events": ["disk_health"]})
    assert admin.get("/api/admin/notifications").get_json()["form"]["mac"] is False


# -- failures that used to go no further than the log ---------------------------

def test_a_scheduled_index_backup_that_fails_is_told(cfg, monkeypatch):
    told = []
    keeper = BackupKeeper(cfg, notify=lambda *a: told.append(a))
    monkeypatch.setattr(keeper, "due", lambda: True)

    def fails():
        keeper.last_error = "/a/private/folder is full"

    monkeypatch.setattr(keeper, "run", fails)
    keeper._look()
    assert told[0][0] == "backup_failed" and "/a/private" not in " ".join(told[0])
    monkeypatch.setattr(keeper, "run", lambda: setattr(keeper, "last_error", None))
    keeper._look()
    assert len(told) == 1


def test_a_drill_that_could_not_reach_a_copy_says_so(cfg):
    from ninaivu.copies.drill import BackupDrill
    told = []
    drill = BackupDrill(cfg, connect_db=lambda: None, notify=lambda *a: told.append(a))
    drill._tell({"status": "attention", "copies": [
        {"name": "mirror", "status": "attention", "reason": "That folder is not there."},
        {"name": "index", "status": "passed"}]})
    assert told[0][0] == "backup_drill" and "mirror" in told[0][2]
    drill._tell({"status": "attention", "copies": [
        {"name": "mirror", "status": "attention", "reason": "stopped"}]})
    assert len(told) == 1
