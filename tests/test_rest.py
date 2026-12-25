"""Ninaivu at rest while nobody uses it, and one copy of the index in memory."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from ninaivu.runtime import apple
from ninaivu.server import pressure, quiet, rest, tuning
from ninaivu.server.workload import Workload
from ninaivu.storage import db, embeddings

GB = 1024 ** 3


@pytest.fixture
def keeper(monkeypatch):
    now = [0.0]
    woken = threading.Event()
    let_go = []
    monkeypatch.setattr(rest.Rest, "let_go", staticmethod(lambda: let_go.append(now[0])))
    monkeypatch.setattr(quiet, "later", lambda work: work())
    kept = rest.Rest(woken.set, clock=lambda: now[0])
    return kept, now, let_go, woken


def test_it_rests_after_half_an_hour_and_wakes_for_the_first_who_comes(keeper):
    kept, now, let_go, woken = keeper
    now[0] = rest.AFTER - 1
    assert not kept.look() and kept.snapshot()["gear"] == rest.READY
    now[0] = rest.AFTER
    assert kept.look() and kept.snapshot()["gear"] == rest.RESTING
    now[0] += 3600
    assert not kept.look(), "once is enough"
    assert let_go == [rest.AFTER]
    kept.used()
    assert woken.wait(5) and kept.snapshot()["gear"] == rest.READY
    assert not kept.look(), "somebody was here a moment ago"


def test_background_work_shows_as_full_power_and_does_not_keep_it_from_resting(keeper):
    kept, now, let_go, _ = keeper
    kept._busy = lambda: True
    assert kept.snapshot()["gear"] == rest.FULL
    now[0] = rest.AFTER
    assert kept.look() and let_go
    assert kept.snapshot() | {"since": 0} == {"gear": rest.FULL, "resting": True, "since": 0,
                                             "after_minutes": 30}


def test_only_a_person_counts():
    class Cfg:
        workload_mode = "balanced"

    workload = Workload(Cfg())
    asked = []
    workload.on_person = lambda: asked.append(1)
    for path in ("/api/status", "/static/js/app.js", "/dav/photo.jpg", "/api/phone-backup/x"):
        workload.noticed(path)
    workload.noticed("/api/thumb/1", background=True)
    assert not asked
    workload.noticed("/api/segments")
    assert asked == [1]


def test_the_vectors_are_let_go_of_and_read_again(scanned):
    cfg, _, _ = scanned
    conn = db.connect(cfg.db_path)
    ids = [r[0] for r in conn.execute("SELECT id FROM assets WHERE kind='picture' LIMIT 2")]
    for n, asset_id in enumerate(ids):
        db.store_embedding(conn, asset_id, "m", 2, bytes([n + 1]) * 8)
    held, buffer, _, _ = db.embedding_store(conn)
    before = bytes(buffer)
    db.release_vectors()
    assert not embeddings._EMBED_CACHE["ids"]
    assert bytes(buffer) == before, "a search under way keeps what it was given"
    again, fresh, _, _ = db.embedding_store(conn)
    assert (again, bytes(fresh)) == (held, before)


def test_a_helper_at_work_or_just_chosen_is_not_ended(monkeypatch):
    class Helper:
        def __init__(self, asked_at, busy=False):
            self.lock, self.asked_at, self.closed = threading.Lock(), asked_at, False
            if busy:
                self.lock.acquire()

        def close(self):
            self.closed = True

    now = apple.time.monotonic()
    old = now - 10 * apple.HELPER_UNUSED
    first, busy, chosen, spare = Helper(old), Helper(old, busy=True), Helper(now), Helper(old)
    monkeypatch.setattr(apple, "_helper", first)
    monkeypatch.setattr(apple, "_extra", [busy, chosen, spare])
    apple.end_idle()
    assert (first.closed, busy.closed, chosen.closed, spare.closed) == (True, False, False, True)
    assert apple._helper is busy and apple._extra == [chosen]


def test_the_index_is_read_in_place_only_on_the_macs_own_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(db.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert db.mapped(tmp_path / "index.db")
    conn = db.connect(tmp_path / "index.db")
    assert conn.execute("PRAGMA mmap_size").fetchone()[0] == db.MAP_LIMIT
    db.close(tmp_path / "index.db")
    monkeypatch.setattr(Path, "home", lambda: Path("/dev"))
    assert not db.mapped(tmp_path / "index.db")
    assert not db.mapped(tmp_path / "gone" / "index.db")


def test_the_whole_mac_stays_under_ninety_percent():
    assert tuning.MEMORY_FRACTION == 0.90
    free = [0]
    meter = pressure.Pressure(None, memory=lambda: (free[0], 64 * GB), cores=16)
    free[0] = int(6.3 * GB)
    assert meter.hold()
    meter._read_at = -1e18
    free[0] = int(6.5 * GB)
    assert not meter.hold()


def test_an_index_read_in_place_is_not_counted_once_for_each_connection():
    machine = {"cores": 18, "memory_bytes": 36 * GB, "gpu": "mps", "apple_silicon": True,
               "library_spinning": False, "tier": "full", "ai_enabled": True, "ffmpeg": True}
    copies = tuning.plan(machine)["usage"]["memory_bytes"]
    assert copies - tuning.plan({**machine, "index_mapped": True})["usage"]["memory_bytes"] > 5 * GB
