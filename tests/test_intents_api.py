"""What Siri and Shortcuts ask of Ninaivu, through the App Intents in the
app's own executable (installers/macos/ninaivu_intents.swift).

The intents prove themselves with the run file's token, the way ``stop.bat``
proves itself to ``/api/admin/shutdown`` — and, as with the shutdown
endpoint, what must **not** work is tested here as carefully as what does:
every route is a 404 without the token, and a wrong token is a 404 too,
never a 403.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path

import pytest

from ninaivu.storage import db

ROUTES = ("/api/admin/intents/backup", "/api/admin/intents/day",
          "/api/admin/intents/ask")


@pytest.fixture()
def console(app):
    """The admin console app, with the stop token wired up as the server does."""
    from ninaivu import create_admin_app

    admin = create_admin_app(app.config["MV_SERVICES"])
    admin.config["MV_STOP_TOKEN"] = "the-right-token"
    return admin


# ---------------------------------------------------------------------------
# The token: the whole of the check
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("route", ROUTES)
def test_without_the_token_nothing_is_answered(console, route):
    response = console.test_client().post(route, json={})
    assert response.status_code == 404


@pytest.mark.parametrize("route", ROUTES)
def test_a_wrong_token_is_a_404_not_a_403(console, route):
    # A route that answers "wrong token" confirms it exists and invites
    # guessing at the right one.
    response = console.test_client().post(route, json={"token": "guess"})
    assert response.status_code == 404


def test_the_token_in_the_header_is_the_same_proof(console):
    # The run file's token travels as the body's ``token`` or the
    # ``X-Ninaivu-Token`` header, as with the shutdown endpoint.
    console.config["MV_BACKUPS"] = None
    response = console.test_client().post("/api/admin/intents/backup",
                                          headers={"X-Ninaivu-Token": "the-right-token"})
    # Not a 404: the proof was accepted, and the answer is that backups are
    # not configured (a 400), which is the keeper's own words.
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# "Back up now"
# ---------------------------------------------------------------------------

def test_backing_up_with_the_token_makes_one(console):
    made = []

    class Keeper:
        last_error = ""

        def run(self):
            made.append(True)
            return Path("somewhere/backup.ninaivu")

        def state(self):
            return {"every_hours": 6}

    console.config["MV_BACKUPS"] = Keeper()
    response = console.test_client().post("/api/admin/intents/backup",
                                          json={"token": "the-right-token"})
    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert made == [True]


def test_a_backup_already_under_way_is_a_409(console):
    class Keeper:
        last_error = ""

        def run(self):
            return None

        def state(self):
            return {}

    console.config["MV_BACKUPS"] = Keeper()
    response = console.test_client().post("/api/admin/intents/backup",
                                          json={"token": "the-right-token"})
    assert response.status_code == 409


def test_backups_that_are_not_configured_say_so(console):
    console.config["MV_BACKUPS"] = None
    response = console.test_client().post("/api/admin/intents/backup",
                                          json={"token": "the-right-token"})
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# "Show this day last year"
# ---------------------------------------------------------------------------

def test_this_day_last_year(monkeypatch):
    import ninaivu.api.intents_api as intents_api

    class Then:
        @staticmethod
        def today():
            return date(2026, 12, 19)

    monkeypatch.setattr(intents_api, "date", Then)
    assert intents_api._day_a_year_ago() == "2025-12-19"

    class Leap:
        @staticmethod
        def today():
            return date(2024, 2, 29)

    monkeypatch.setattr(intents_api, "date", Leap)
    # The year before a 29th of February has none of its own: the 28th.
    assert intents_api._day_a_year_ago() == "2023-02-28"


def test_the_day_endpoint_counts_that_day(console, people):
    # One photograph of a day a year ago, counted as the owner sees it.
    cfg = console.config["MV_CONFIG"]
    conn = db.connect(cfg.db_path)
    conn.execute("INSERT INTO assets(root, rel_path, filename, kind, date_key, captured_at) "
                 "VALUES (?, '2025/feb28.jpg', 'feb28.jpg', 'picture', '2025-02-28', ?)",
                 (cfg.active_root, time.mktime((2025, 2, 28, 12, 0, 0, 0, 0, -1))))
    conn.commit()

    response = console.test_client().post("/api/admin/intents/day",
                                          json={"token": "the-right-token",
                                              "date": "2025-02-28"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["date"] == "2025-02-28"
    assert body["count"] >= 1


def test_a_day_that_is_not_a_day_falls_back_to_the_day_a_year_ago(console, people):
    response = console.test_client().post("/api/admin/intents/day",
                                          json={"token": "the-right-token",
                                              "date": "not a day"})
    assert response.status_code == 200
    body = response.get_json()
    # The fallback is today's month and day, one year back.
    expected = date.today().replace(year=date.today().year - 1).isoformat()
    assert body["date"] == expected


# ---------------------------------------------------------------------------
# "Ask Ninaivu"
# ---------------------------------------------------------------------------

@pytest.fixture()
def asking(console, people, monkeypatch):
    """Ask Ninaivu switched on, whatever the machine has downloaded.

    The feature is offered when the household's setting is on and the writing
    model is there (server/features.py); a test should not depend on whether
    this machine happens to have one.
    """
    from ninaivu.server import features
    monkeypatch.setattr(features, "model_ready", lambda need: True)
    console.config["MV_CONFIG"].ask_ninaivu = True
    return console


def test_asking_with_the_token_is_answered(asking):
    response = asking.test_client().post("/api/admin/intents/ask",
                                         json={"token": "the-right-token",
                                             "question": "how many photos are there?"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert isinstance(body["total"], int)
    assert isinstance(body["text"], str) and body["text"]


def test_an_empty_question_is_refused(asking):
    response = asking.test_client().post("/api/admin/intents/ask",
                                         json={"token": "the-right-token",
                                             "question": "   "})
    assert response.status_code == 400


def test_a_question_that_is_too_long_is_refused(asking):
    response = asking.test_client().post("/api/admin/intents/ask",
                                         json={"token": "the-right-token",
                                             "question": "x" * 501})
    assert response.status_code == 400


def test_with_ask_ninaivu_off_the_route_is_not_there(console, people, monkeypatch):
    from ninaivu.server import features
    monkeypatch.setattr(features, "model_ready", lambda need: False)
    console.config["MV_CONFIG"].ask_ninaivu = False
    response = console.test_client().post("/api/admin/intents/ask",
                                          json={"token": "the-right-token",
                                              "question": "how many photos are there?"})
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# The intents themselves (installers/macos/ninaivu_intents.swift)
# ---------------------------------------------------------------------------

_SWIFT = Path(__file__).resolve().parents[1] / "installers/macos/ninaivu_intents.swift"
#: The window and the menu bar icon, compiled into the same executable.
_PANEL = sorted((_SWIFT.parent / "panel").glob("*.swift"))
_HAS_SWIFT = sys.platform == "darwin" and bool(shutil.which("swiftc")
                                               or shutil.which("xcrun"))


@pytest.mark.skipif(not _HAS_SWIFT, reason="needs a Mac with the Swift compiler")
def test_the_app_intents_compile(tmp_path):
    """The intents file compiles, so a build never ships a broken executable.

    Compiled the way runtime/apple.py compiles the Apple helper, and the way
    installers/macos/build.sh will: one module, arm64, against the system
    SDK, the Command Line Tools' compiler told where its SDK is.
    """
    from ninaivu.runtime import apple                              # noqa: PLC0415

    compilers = apple.compilers()
    assert compilers, "no Swift compiler, though the test says there is one"
    out = tmp_path / "intents"
    done = None
    for compiler in compilers:
        arguments = [compiler, "-O", "-parse-as-library",
                     "-target", "arm64-apple-macos14.0"]
        if "CommandLineTools" in compiler:
            sdk = Path(compiler).parents[2] / "SDKs" / "MacOSX.sdk"
            if sdk.is_dir():
                arguments += ["-sdk", str(sdk)]
        arguments += [str(_SWIFT), *map(str, _PANEL), "-o", str(out)]
        done = subprocess.run(arguments, capture_output=True, text=True, timeout=300)
        if done.returncode == 0:
            break
    assert done is not None and done.returncode == 0, done.stderr
    assert out.is_file()


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("xcrun"),
                    reason="Apple's App Intents tools are on a Mac")
def test_siri_is_told_of_the_intents_and_every_phrase_says_ninaivu(tmp_path):
    """build.sh's way: the compiler gathers the intents' constant values and
    Xcode's metadata tool turns them into Metadata.appintents, which is what
    Siri and Shortcuts read. Every phrase names the app, so each is said with
    "Ninaivu" in it."""
    import json                                                        # noqa: PLC0415
    meta = subprocess.run(["xcrun", "--find", "appintentsmetadataprocessor"],
                          capture_output=True, text=True, timeout=60).stdout.strip()
    if not meta:
        pytest.skip("Xcode's App Intents metadata tool is not here")
    sdk = subprocess.run(["xcrun", "--show-sdk-path"], capture_output=True, text=True,
                         timeout=60).stdout.strip()
    protocols = tmp_path / "protocols.json"
    protocols.write_text(json.dumps(["AppIntent", "AppShortcutsProvider", "AppEntity",
                                     "EntityQuery", "AppEnum"]))
    consts, binary = tmp_path / "intents.swiftconstvalues", tmp_path / "ninaivu"
    done = subprocess.run(
        ["xcrun", "swiftc", "-O", "-wmo", "-parse-as-library", "-target", "arm64-apple-macos14.0",
         "-sdk", sdk, "-module-name", "Ninaivu", "-emit-const-values-path", str(consts),
         "-Xfrontend", "-const-gather-protocols-file", "-Xfrontend", str(protocols),
         str(_SWIFT), *map(str, _PANEL), "-o", str(binary)], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr
    (tmp_path / "sources.txt").write_text("".join(f"{path}\n" for path in (_SWIFT, *_PANEL)))
    (tmp_path / "consts.txt").write_text(f"{consts}\n")
    done = subprocess.run(
        [meta, "--output", str(tmp_path / "out"),
         "--toolchain-dir", str(Path(meta).parents[2]), "--module-name", "Ninaivu",
         "--sdk-root", sdk, "--xcode-version", "0", "--platform-family", "macOS",
         "--deployment-target", "14.0", "--target-triple", "arm64-apple-macos14.0",
         "--source-file-list", str(tmp_path / "sources.txt"),
         "--swift-const-vals-list", str(tmp_path / "consts.txt"),
         "--binary-file", str(binary)], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr
    data = json.loads((tmp_path / "out" / "Metadata.appintents" / "extract.actionsdata").read_text())
    assert set(data["actions"]) == {"BackUpNow", "ShowThisDayLastYear", "AskNinaivu",
                                    "SearchNinaivu"}
    phrases = [p["key"] for shortcut in data["autoShortcuts"] for p in shortcut["phraseTemplates"]]
    assert phrases and all("${applicationName}" in phrase for phrase in phrases)
    assert "${applicationName} memories" in phrases


#: The probe's entry point: the same client the intents use, pointed at a
#: running Ninaivu in the state directory the environment names. Compiled
#: together with the intents file whose own entry point ("@main") is taken
#: out, so the client under test is the one that ships.
_SWIFT_PROBE_MAIN = """
import Foundation

let env = ProcessInfo.processInfo.environment

do {
    let record = try NinaivuServer.record()
    print("RECORD scheme=\\(record.scheme) ports=\\(record.ports.map(String.init).joined(separator: ",")) token=\\(record.token.count)")
} catch {
    print("ERROR \\(NinaivuServer.words(error))")
    exit(1)
}

do {
    var body: [String: Any] = [:]
    let day = env["PROBE_DATE"] ?? ""
    if !day.isEmpty { body["date"] = day }
    let answer = try await NinaivuServer.post("/api/admin/intents/day", body: body, timeout: 15)
    print("DAY count=\\(answer["count"] as? Int ?? -1) date=\\(answer["date"] as? String ?? "")")
} catch {
    print("ERROR \\(NinaivuServer.words(error))")
    exit(1)
}

do {
    let answer = try await NinaivuServer.post("/api/admin/intents/ask",
                                              body: ["question": env["PROBE_QUESTION"] ?? ""],
                                              timeout: 30)
    print("ASK total=\\(answer["total"] as? Int ?? -1) text=\\(answer["text"] as? String ?? "")")
} catch {
    print("ERROR \\(NinaivuServer.words(error))")
    exit(1)
}

exit(0)
"""


@pytest.mark.skipif(not _HAS_SWIFT, reason="needs a Mac with the Swift compiler")
def test_the_intents_client_talks_to_a_running_ninaivu(tmp_path, app, people,
                                                        monkeypatch):
    """The client the intents ship with, against a real running Ninaivu.

    The intents file is compiled with its entry point taken out (the one
    "@main" line) and a probe entry point put in its place, so what runs is
    the client that ships: the state directory found as the app finds it, the
    run file read as the server writes it, the token posted to the loopback
    port, the answer parsed.
    """
    from ninaivu.runtime import apple                              # noqa: PLC0415
    from ninaivu.server import features, runfile                     # noqa: PLC0415

    # The probe compiles the way the file itself does, minus the entry point.
    source = _SWIFT.read_text()
    assert "\n@main\n" in source, "the intents file no longer marks its entry point"
    stripped = "\n".join(line for line in source.splitlines()
                         if line.strip() != "@main") + "\n"
    lib = tmp_path / "intents_probe.swift"
    lib.write_text(stripped)
    main = tmp_path / "main.swift"
    main.write_text(_SWIFT_PROBE_MAIN)
    probe = tmp_path / "probe"

    compilers = apple.compilers()
    done = None
    for compiler in compilers:
        arguments = [compiler, "-O", "-target", "arm64-apple-macos14.0"]
        if "CommandLineTools" in compiler:
            sdk = Path(compiler).parents[2] / "SDKs" / "MacOSX.sdk"
            if sdk.is_dir():
                arguments += ["-sdk", str(sdk)]
        arguments += [str(lib), str(main), *map(str, _PANEL), "-o", str(probe)]
        done = subprocess.run(arguments, capture_output=True, text=True, timeout=300)
        if done.returncode == 0:
            break
    assert done is not None and done.returncode == 0, done.stderr

    # A real server, on a real port, with a run file as the server writes it.
    from ninaivu import create_admin_app
    from werkzeug.serving import make_server

    monkeypatch.setattr(features, "model_ready", lambda need: True)
    cfg = app.config["MV_CONFIG"]
    cfg.ask_ninaivu = True
    console = create_admin_app(app.config["MV_SERVICES"])
    console.config["MV_STOP_TOKEN"] = "the-right-token"

    # One photograph of a day a year ago, to be counted.
    conn = db.connect(cfg.db_path)
    conn.execute("INSERT INTO assets(root, rel_path, filename, kind, date_key, captured_at) "
                 "VALUES (?, '2025/feb28.jpg', 'feb28.jpg', 'picture', '2025-02-28', ?)",
                 (cfg.active_root, time.mktime((2025, 2, 28, 12, 0, 0, 0, 0, -1))))
    conn.commit()

    server = make_server("127.0.0.1", 0, console, threaded=True)
    state = tmp_path / "state"
    runfile.write(state, port=server.server_port, admin_port=0,
                  token="the-right-token", scheme="http")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("NINAIVU_")}
        env.update(NINAIVU_STATE_DIR=str(state), PROBE_DATE="2025-02-28",
                   PROBE_QUESTION="how many photos are there?")
        done = subprocess.run([str(probe)], env=env,
                              capture_output=True, text=True, timeout=90)
        assert done.returncode == 0, done.stdout + done.stderr
        lines = done.stdout.splitlines()
        assert any(line.startswith("RECORD scheme=http") for line in lines), lines
        day = [line for line in lines if line.startswith("DAY ")]
        assert day and int(day[0].split("count=")[1].split()[0]) >= 1, lines
        assert any(line.startswith("ASK total=") for line in lines), lines
    finally:
        server.shutdown()
        thread.join(timeout=10)
