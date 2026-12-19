"""Shortcuts on an iPhone, an iPad or another Mac (cli/shortcuts.py).

They have no run file to read, so they carry the Shortcut key, and the key
counts only from the home network or Tailscale. What must not work is tested
as carefully as what does: no key, a wrong key, an old key, the internet and
a proxy are all refused, and never with a word about the key.
"""
from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from ninaivu.api import intents_api
from ninaivu.cli import shortcuts

BACKUP = "/api/admin/intents/backup"


@pytest.fixture()
def console(app):
    from ninaivu import create_admin_app

    admin = create_admin_app(app.config["MV_SERVICES"])
    admin.config["MV_STOP_TOKEN"] = "the-right-token"
    admin.config["MV_BACKUPS"] = None          # proven: a 400, not a 404
    return admin


@pytest.fixture()
def key(console):
    return intents_api.make_key(Path(console.config["MV_CONFIG"].state_dir))


def _post(console, key, address, **headers):
    return console.test_client().post(
        BACKUP, headers={intents_api.KEY_HEADER: key, **headers},
        environ_base={"REMOTE_ADDR": address})


@pytest.mark.parametrize("address", ["192.168.1.20", "10.0.0.7", "100.101.102.103",
                                     "fe80::1", "127.0.0.1"])
def test_the_key_counts_from_home_and_tailscale(console, key, address):
    assert _post(console, key, address).status_code == 400


def test_the_key_does_not_count_from_the_internet(console, key):
    # The console turns the internet away before any route (a 403); were it
    # ever let through, the route itself would still answer 404.
    assert _post(console, key, "8.8.8.8").status_code in (403, 404)


def test_a_wrong_key_is_a_404(console, key):
    assert _post(console, "guess", "192.168.1.20").status_code == 404


def test_through_a_proxy_the_key_does_not_count(console, key):
    response = _post(console, key, "127.0.0.1", **{"X-Forwarded-For": "8.8.8.8"})
    assert response.status_code in (403, 404)


def test_a_new_key_turns_the_old_one_away(console, key):
    intents_api.make_key(Path(console.config["MV_CONFIG"].state_dir))
    assert _post(console, key, "192.168.1.20").status_code == 404


def test_only_the_digest_is_kept_and_only_for_this_account(console, key):
    kept = Path(console.config["MV_CONFIG"].state_dir) / intents_api.KEY_FILE
    assert key not in kept.read_text()
    assert kept.stat().st_mode & 0o777 == 0o600


def test_the_four_shortcuts_are_written(tmp_path, monkeypatch):
    monkeypatch.setattr(shortcuts, "_sign", lambda unsigned, signed: False)
    written = shortcuts.write(tmp_path, "http://ninaivu.local", "http://ninaivu-admin.local:3000",
                              "the-key")
    names = sorted(path.stem for path, _ in written)
    assert names == ["Ask Spectrum", "Search Spectrum", "Spectrum backup", "Spectrum memories"]
    backup = plistlib.loads((tmp_path / "Spectrum backup.shortcut").read_bytes())
    request = backup["WFWorkflowActions"][0]["WFWorkflowActionParameters"]
    assert request["WFURL"] == "http://ninaivu-admin.local:3000/api/admin/intents/backup"
    header = request["WFHTTPHeaders"]["Value"]["WFDictionaryFieldValueItems"][0]
    assert header["WFValue"]["Value"]["string"] == "the-key"
    memories = plistlib.loads((tmp_path / "Spectrum memories.shortcut").read_bytes())
    assert memories["WFWorkflowActions"][0]["WFWorkflowActionParameters"]["WFURLActionURL"] \
        == "http://ninaivu.local/#memories"
    # The family app's two carry no key: they only open its address.
    assert b"the-key" not in (tmp_path / "Search Spectrum.shortcut").read_bytes()


def test_every_variable_points_at_an_action_that_is_there():
    for workflow in shortcuts.build("http://a", "http://b", "k").values():
        made = {a["WFWorkflowActionParameters"].get("UUID")
                for a in workflow["WFWorkflowActions"]}
        for action in workflow["WFWorkflowActions"]:
            for value in action["WFWorkflowActionParameters"].values():
                if isinstance(value, dict) and "Value" in value \
                        and isinstance(value["Value"], dict):
                    for spot in value["Value"].get("attachmentsByRange", {}).values():
                        assert spot["OutputUUID"] in made
