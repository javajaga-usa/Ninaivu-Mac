"""Holding sleep off while the server runs.

A library that goes to sleep does not refuse connections, it swallows them —
the phone waits, then reports a timeout, and it reads as a firewall fault. So
this is worth getting right on each platform, and worth being honest about
when the request is refused.
"""

import subprocess
import sys

from ninaivu.utils.awake import KeepAwake


# --- macOS and Linux -------------------------------------------------------

def test_macos_runs_caffeinate_bound_to_our_pid(monkeypatch):
    seen = {}

    def fake_popen(command, **kwargs):
        seen["command"] = command
        return type("P", (), {"terminate": lambda s: None,
                              "wait": lambda s, timeout=None: 0,
                              "kill": lambda s: None})()

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    keeper = KeepAwake()
    assert keeper.start() is True
    assert seen["command"][:2] == ["caffeinate", "-s"]
    assert "-w" in seen["command"], (
        "without -w the helper outlives Ninaivu and the machine never sleeps again")
    assert keeper.how == "caffeinate"


def test_linux_uses_systemd_inhibit_when_present(monkeypatch):
    seen = {}

    def fake_popen(command, **kwargs):
        seen["command"] = command
        return type("P", (), {"terminate": lambda s: None,
                              "wait": lambda s, timeout=None: 0,
                              "kill": lambda s: None})()

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("ninaivu.utils.awake._which", lambda program: True)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    keeper = KeepAwake("Serving")
    assert keeper.start() is True
    assert seen["command"][0] == "systemd-inhibit"
    assert "--what=sleep:idle" in seen["command"]


def test_linux_without_systemd_inhibit_says_so(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("ninaivu.utils.awake._which", lambda program: False)
    keeper = KeepAwake()
    assert keeper.start() is False
    assert "systemd-inhibit" in keeper.describe()


def test_a_missing_caffeinate_is_not_fatal(monkeypatch):
    def boom(*a, **k):
        raise OSError("no such file")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "Popen", boom)
    assert KeepAwake().start() is False


# --- the flag ---------------------------------------------------------------

def test_allow_sleep_is_off_by_default():
    from ninaivu.__main__ import build_parser

    assert build_parser().parse_args([]).allow_sleep is False


def test_allow_sleep_can_be_asked_for():
    from ninaivu.__main__ import build_parser

    assert build_parser().parse_args(["--allow-sleep"]).allow_sleep is True


def test_it_works_as_a_context_manager(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("ninaivu.utils.awake._which", lambda program: False)
    with KeepAwake() as keeper:
        assert keeper.active is False       # refused here, but no exception
