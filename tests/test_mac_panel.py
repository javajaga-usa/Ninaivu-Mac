"""The Mac's own Control Panel: what its window is told (desktop/bridge.py)
and the Ninaivu.app a checkout makes for itself (desktop/mac_app.py)."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ninaivu.desktop import bridge as bridging
from ninaivu.desktop import mac_app

ROOT = Path(__file__).resolve().parents[1]


class Controller:
    """A Ninaivu that starts and stops at once."""

    def __init__(self, folder: Path) -> None:
        self.root = self.logs = folder
        self.settings = {"arguments": []}
        self.running = False
        self.went_back = False
        self.on_progress = None

    def record(self):
        return {"scheme": "https"} if self.running else None

    def start(self):
        self.on_progress("starting", 0.0, None)
        self.running = True
        return "Ninaivu is running."

    def stop(self):
        self.running = False
        return "Ninaivu has stopped."

    def capture_running_settings(self):
        pass

    def server_url(self, admin):
        return "https://ninaivu.local:3000" if admin else "https://ninaivu.local"

    def local_url(self, admin):
        return "https://127.0.0.1:3000" if admin else "https://127.0.0.1"


@pytest.fixture()
def panel(tmp_path):
    controller, out = Controller(tmp_path), io.StringIO()
    monitor = SimpleNamespace(sample=lambda: {"record": controller.record(), "cpu": 12.0})
    made = bridging.Bridge(out, controller=controller, monitor=monitor)
    made.said = lambda kind: [e for e in map(json.loads, out.getvalue().splitlines())
                              if e["event"] == kind]
    yield made
    made.close()


def _until(what, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = what()
        if found:
            return found
        time.sleep(0.01)
    raise AssertionError("it never came")


def test_the_reading_says_what_the_window_shows(panel):
    assert (panel.reading()["state"], panel.reading()["status"]) == ("stopped", "Stopped")
    panel.controller.running = True
    shown = panel.reading()
    assert (shown["state"], shown["card"], shown["https"]) == ("running", None, True)
    assert shown["family"] == "https://ninaivu.local"
    panel.controller.settings["arguments"] = ["--cert=mine.pem"]
    assert panel.reading()["https"] is False        # not Ninaivu's own certificate
    json.dumps(shown)


def test_start_stop_and_restart(panel):
    panel.told({"do": "start"})
    assert _until(lambda: panel.said("done"))[0]["message"] == "Ninaivu is running."
    _until(lambda: not panel.busy)
    panel.told({"do": "restart"})
    _until(lambda: len(panel.said("done")) == 2)
    assert panel.controller.running
    panel.told({"do": "stop"})
    _until(lambda: len(panel.said("done")) == 3)
    assert not panel.controller.running


def test_one_thing_at_a_time_and_a_failure_is_said(panel):
    go = threading.Event()

    def slow():
        go.wait(10)
        raise RuntimeError("the port is taken")
    assert panel.run("Starting", slow)
    shown = panel.reading()
    assert (shown["state"], shown["own"]) == ("busy", True)
    assert shown["card"]["title"]
    assert not panel.run("Stopping", panel.controller.stop)
    go.set()
    assert _until(lambda: panel.said("error"))[0]["message"] == "the port is taken"


def test_opening_a_photograph_starts_ninaivu_first(panel):
    panel.told({"do": "open", "page": "family", "place": "#photo-12"})
    assert _until(lambda: panel.said("open"))[0]["url"] == "https://127.0.0.1/#photo-12"
    assert panel.controller.running


@pytest.mark.parametrize("place", ["#photo-", "#photo-1x", "//evil.example", "#photo-1\n",
                                   "@evil.example/", "#search-a b", "#search-<b>"])
def test_only_a_photograph_or_a_search_may_be_asked_for(panel, place):
    panel.controller.running = True
    panel.open_page("family", place)
    assert panel.said("open")[0]["url"] == "https://127.0.0.1"


def test_a_question_waits_for_its_answer(panel):
    answers = []
    asking = threading.Thread(target=lambda: answers.append(panel.ask("Trust?", "Really?", yes="Trust")))
    asking.start()
    question = _until(lambda: panel.said("ask"))[0]
    panel.told({"do": "answer", "id": question["id"], "yes": True})
    asking.join(10)
    assert answers == [True]
    # The app going is a no.
    asking = threading.Thread(target=lambda: answers.append(panel.ask("Trust?", "Really?")))
    asking.start()
    _until(lambda: len(panel.said("ask")) == 2)
    panel.close()
    asking.join(10)
    assert answers == [True, False]


def test_nonsense_on_the_pipe_is_passed_over(panel):
    panel.listen(io.StringIO('no\n[1]\n{"do": "format-disk"}\n{"do": "logs", "source": "../../etc"}\n'))
    assert panel._following is None and not panel.busy


def test_the_log_is_followed(panel, tmp_path):
    (tmp_path / "server.log").write_text("first line\n")
    follower = threading.Thread(target=panel.follow, daemon=True)
    follower.start()
    panel.told({"do": "logs", "source": "server"})
    assert "first line" in _until(lambda: [e for e in panel.said("log") if e["text"]])[0]["text"]
    panel.close()
    follower.join(10)
    assert not follower.is_alive()


# ---------------------------------------------------------------------------
# The app itself
# ---------------------------------------------------------------------------

@pytest.fixture()
def checkout(tmp_path, monkeypatch):
    """A set-up checkout, with two Applications folders of its own."""
    root = tmp_path / "checkout"
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").write_text("")
    (root / "ninaivu").mkdir()
    (root / "ninaivu" / "__init__.py").write_text("__version__ = '1.0.0'\n")
    macos = root / "installers" / "macos"
    macos.mkdir(parents=True)
    # Stands in for the compiler: an app with only its mark in it.
    (macos / "build.sh").write_text(
        'app="$2/Ninaivu.app/Contents/Resources"; mkdir -p "$app"\n'
        'printf %s "$NINAIVU_CHECKOUT_MARK" > "$app/ninaivu-checkout.json"\n')
    everybody, own = tmp_path / "Applications", tmp_path / "home" / "Applications"
    everybody.mkdir()
    own.mkdir(parents=True)
    monkeypatch.setattr(mac_app, "folders", lambda: (everybody, own))
    monkeypatch.setattr(mac_app, "_register", lambda *a, **k: None)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv(mac_app.SWITCH, raising=False)
    return SimpleNamespace(root=root, everybody=everybody, own=own, build=macos / "build.sh")


def test_the_app_is_made_once_and_again_when_its_sources_change(checkout):
    app = mac_app.make(checkout.root)
    assert app == checkout.everybody / "Ninaivu.app"
    assert mac_app.current(checkout.root) == app
    checkout.build.write_text(checkout.build.read_text() + "# newer\n")
    assert mac_app.current(checkout.root) is None and mac_app.installed(checkout.root) == app
    assert mac_app.make(checkout.root) == app
    assert mac_app.current(checkout.root) == app
    assert [p.name for p in checkout.everybody.iterdir()] == ["Ninaivu.app"]    # nothing left behind
    assert mac_app.remove(checkout.root) == app and not app.exists()


def test_an_app_it_did_not_make_is_never_replaced(checkout):
    other = checkout.everybody / "Ninaivu.app"
    other.mkdir()
    (other / "theirs").write_text("theirs")
    assert mac_app.make(checkout.root) == checkout.own / "Ninaivu.app"
    mac_app.remove(checkout.root)
    (checkout.own / "Ninaivu.app").mkdir()
    with pytest.raises(mac_app.NotMade):
        mac_app.make(checkout.root)
    assert mac_app.remove(checkout.root) is None
    assert (other / "theirs").read_text() == "theirs"


def test_an_app_for_another_checkout_stays_until_that_folder_is_gone(checkout, tmp_path):
    app = mac_app.make(checkout.root)
    renamed = tmp_path / "Ninaivu-Mac"
    shutil.copytree(checkout.root, renamed)
    assert mac_app.place(renamed) == checkout.own / "Ninaivu.app"
    shutil.rmtree(checkout.root)                    # renamed, that is
    assert mac_app.current(renamed) is None         # it runs the old folder still
    assert mac_app.make(renamed) == app
    assert mac_app.read_mark(app)["root"] == str(renamed)


def test_a_failed_build_leaves_the_app_there_was(checkout, monkeypatch):
    app = mac_app.make(checkout.root)
    checkout.build.write_text("exit 1\n")
    with pytest.raises(mac_app.NotMade, match="xcode-select"):
        mac_app.make(checkout.root)
    assert mac_app.installed(checkout.root) == app
    opened = []
    monkeypatch.setattr(mac_app.subprocess, "run", _recording(opened, subprocess.run))
    assert mac_app.open_app(checkout.root)
    assert opened == [["/usr/bin/open", str(app)]]


def _recording(opened, real):
    def run(command, **options):
        if command[0] == "/usr/bin/open":
            opened.append(command)
            return SimpleNamespace(returncode=0)
        return real(command, **options)
    return run


def test_the_switch_and_ci_make_none(checkout, monkeypatch):
    assert mac_app.supported(checkout.root)
    monkeypatch.setenv(mac_app.SWITCH, "0")
    assert not mac_app.supported(checkout.root) and not mac_app.open_app(checkout.root)
    monkeypatch.delenv(mac_app.SWITCH)
    monkeypatch.setenv("CI", "true")
    assert not mac_app.supported(checkout.root)


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc"), reason="needs a Mac with Swift")
def test_a_checkouts_app_is_really_built(tmp_path):
    """build.sh --checkout: compiled, signed, its links named, no Python in it."""
    import os                                                       # noqa: PLC0415
    import plistlib                                                 # noqa: PLC0415
    env = {**os.environ, "NINAIVU_CHECKOUT_MARK": json.dumps({"root": str(ROOT), "stamp": "x"}),
           "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"}
    done = subprocess.run(["/bin/bash", str(ROOT / "installers/macos/build.sh"), "--checkout", str(tmp_path)],
                          env=env, capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    app = tmp_path / "Ninaivu.app"
    assert mac_app.read_mark(app) == {"root": str(ROOT), "stamp": "x"}
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert "ninaivu" in info["CFBundleURLTypes"][0]["CFBundleURLSchemes"]
    assert not list(app.rglob("python*"))
    assert subprocess.run(["codesign", "--verify", "--deep", str(app)], timeout=60).returncode == 0
    where = subprocess.run([str(app / "Contents/MacOS/ninaivu-launcher"), "--where"],
                           capture_output=True, text=True, timeout=60)
    if (ROOT / ".venv" / "bin" / "python").exists():
        assert where.returncode == 0 and str(ROOT) in where.stdout
    else:                                               # a CI checkout has no .venv: it says so
        assert where.returncode == 1 and str(ROOT) in where.stderr
