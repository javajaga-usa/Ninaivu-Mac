"""The fourteenth audit (27 October 2026): what docs/development/audit-2026-10-26.md
found (A-01..A-05) and what a look at main since 3.3.0 found (B-01..B-03).

A-01  a deleted account's replica session became the next account's, an
      administrator's included, because the id is given again.
A-02  a new password or "Sign out everywhere" on the Mac left the Pi's
      sessions signed in.
A-03  an upload whose multipart part gives no length wrote past the free space
      kept for the index.
A-04  a setting changed on its own never reached the Pi.
A-05  ffmpeg for the trial and display copies was lowered by Python run
      between fork and exec, unsafe in a server with threads.
B-01  with Ninaivu.app moved while it ran, the console's restart (an import's
      too) failed on the Python and the folder that were no longer there.
B-02  a package installed after such a move is used only once Ninaivu is
      opened again; the page did not say so.
B-03  a full export made in Maintenance mode put the computer it was imported
      on into Maintenance too.
"""

from __future__ import annotations

import io
import json
import shutil
from types import SimpleNamespace

import pytest
from werkzeug.datastructures import FileStorage

from ninaivu.server import auth
from ninaivu.storage import db


def _two_generations(tmp_path):
    old_path, new_path = tmp_path / "old.db", tmp_path / "new.db"
    old = db.init_db(old_path)
    auth.init_auth_schema(old)
    auth.create_user(old, "owner", "ownerpassword1", role=auth.ROLE_ADMIN)
    return old_path, new_path, old


def _next_generation(old, new_path):
    new = db.init_db(new_path)
    old.backup(new)
    auth.init_auth_schema(new)
    # A hand-over carries none of the Pi's sessions (replica/publish.slim).
    new.execute("DELETE FROM sessions")
    new.commit()
    return new


# --- A-01 ------------------------------------------------------------------------


# --- A-02 ------------------------------------------------------------------------


# --- A-03 ------------------------------------------------------------------------

def _stage_with_free(tmp_path, monkeypatch, free_above_floor, size):
    from ninaivu.media import phone_backup, upload_review
    conn = db.init_db(tmp_path / "index.db")
    cfg = SimpleNamespace(state_dir=tmp_path, upload_quota_gb=0)
    upload = FileStorage(stream=io.BytesIO(b"x" * size), filename="clip.mp4")
    assert upload.content_length == 0                   # a browser's part says nothing
    written = []

    def usage(_):
        done = sum(p.stat().st_size for p in (tmp_path / "pending-uploads").rglob("*.mp4"))
        written.append(done)
        return shutil._ntuple_diskusage(10 ** 12, 0,
                                        phone_backup.KEEP_FREE_BYTES + free_above_floor - done)

    monkeypatch.setattr(upload_review.shutil, "disk_usage", usage)
    monkeypatch.setattr(upload_review, "SPACE_CHECK_EVERY", 4096)
    monkeypatch.setattr(upload_review, "_refuse_oversized", lambda _: None)
    monkeypatch.setattr(upload_review.scanner, "build_record",
                        lambda *a: {"kind": "video", "date_key": "", "size": size})
    return upload_review.stage(conn, cfg, upload, "clip.mp4", "/library", "", 1)


def test_an_upload_stops_before_the_free_space_kept_for_the_index(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="not enough free space"):
        _stage_with_free(tmp_path, monkeypatch, free_above_floor=1024, size=4096)
    assert not list((tmp_path / "pending-uploads").rglob("*.mp4"))


def test_an_upload_stops_part_way_when_the_space_runs_out(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="not enough free space"):
        _stage_with_free(tmp_path, monkeypatch, free_above_floor=3 * 1024 * 1024 + 10_000,
                         size=8 * 1024 * 1024)
    assert not list((tmp_path / "pending-uploads").rglob("*.mp4"))


def test_an_upload_with_room_is_written_whole(tmp_path, monkeypatch):
    result = _stage_with_free(tmp_path, monkeypatch, free_above_floor=10 ** 9, size=3 * 1024 * 1024)
    assert result["status"] == "pending"
    staged = list((tmp_path / "pending-uploads").rglob("*.mp4"))
    assert [p.stat().st_size for p in staged] == [3 * 1024 * 1024]


# --- A-04 ------------------------------------------------------------------------

# The Pi's hand-over folder and its keeper (replica/publish.Publisher) were
# retired in 4.0, and these two tests with them.


# --- A-05 ------------------------------------------------------------------------

# The smaller-videos trial and the display copies (media/video_trial.py,
# mugil/display.py) were removed, and these three tests with them.


# --- B-01 / B-02 ----------------------------------------------------------------

def test_a_restart_after_the_app_moved_runs_from_where_it_is_now(monkeypatch, tmp_path):
    from ninaivu.api import server_api
    from ninaivu.media import components
    moved = tmp_path / "Moved.app" / "python3.12"
    moved.parent.mkdir()
    moved.write_text("")
    started = {}

    def popen(command, **kwargs):
        started.update(command=command, cwd=kwargs["cwd"])
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(components.sys, "executable", str(tmp_path / "gone" / "python3"))
    monkeypatch.setattr(components, "_running_program", lambda: str(moved))
    monkeypatch.setattr(server_api, "ROOT", tmp_path / "gone")
    monkeypatch.setattr(server_api, "RESTART_LOG", tmp_path / "restart.log")
    monkeypatch.setattr(server_api, "_cfg", lambda: SimpleNamespace(state_dir=tmp_path))
    monkeypatch.setattr(server_api.subprocess, "Popen", popen)
    server_api._spawn_relauncher(None)
    assert started["command"][0] == str(moved)
    assert started["cwd"] == str(moved.parent)


def test_a_restart_with_the_app_gone_says_what_to_do(monkeypatch, tmp_path):
    from ninaivu.api import server_api
    from ninaivu.media import components
    monkeypatch.setattr(components.sys, "executable", str(tmp_path / "gone" / "python3"))
    monkeypatch.setattr(components, "_running_program", lambda: "")
    with pytest.raises(OSError, match="open it again"):
        server_api._spawn_relauncher(None)


def test_a_package_installed_after_a_move_says_to_open_ninaivu_again(monkeypatch, tmp_path):
    from ninaivu.media import components
    moved = tmp_path / "python3.12"
    moved.write_text("")
    monkeypatch.setattr(components.sys, "executable", str(tmp_path / "gone" / "python3"))
    monkeypatch.setattr(components, "_running_program", lambda: str(moved))
    entry = next(cid for cid, e in components.CATALOGUE.items()
                 if e["kind"] == "package" and not e.get("restart"))
    # Exercise the missing-package branch even on a fully installed machine.
    monkeypatch.setitem(components.CATALOGUE[entry], 'present', lambda: False)
    assert components.describe(entry)["needs_restart"] is True


# --- B-03 ------------------------------------------------------------------------

def test_a_full_import_keeps_this_computers_maintenance_state(tmp_path, monkeypatch):
    from ninaivu.cli import backup_restore as restore
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    (here / "config.json").write_text(json.dumps({
        "home_name": "there", "workload_mode": "maintenance",
        "maintenance_before": {"mode": "overnight", "since": 1}}))
    (there / "config.json").write_text(json.dumps({"workload_mode": "balanced"}))
    restore._keep_this_computer(there / "config.json", here / "config.json")
    settings = json.loads((here / "config.json").read_text())
    assert settings["home_name"] == "there"
    assert settings["workload_mode"] == "balanced" and "maintenance_before" not in settings
