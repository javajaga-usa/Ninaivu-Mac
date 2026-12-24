"""A description of every photograph, kept, searched and shown; and the pinned
downloads of the AI models page.
"""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from ninaivu.media import model_catalog
from ninaivu.runtime import describer as describer_mod
from ninaivu.runtime.describer import Describer
from ninaivu.storage import db, descriptions


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_a_file_pinned_by_its_git_blob_id_is_checked_by_it(tmp_path):
    model_catalog.configure(tmp_path / "models")
    try:
        blob = b'{"model": "a tokenizer"}\n'
        git = hashlib.sha1(b"blob %d\0" % len(blob) + blob).hexdigest()
        entry = {"url": "https://example.invalid/tokenizer.json", "name": "tokenizer.json",
                 "folder": "pinned", "bytes": len(blob), "git_sha1": git}
        path = model_catalog.download_file(entry, opener=lambda *a, **k: _Response(blob))
        assert path.read_bytes() == blob
        with pytest.raises(model_catalog.ChecksumMismatch):
            model_catalog.download_file({**entry, "git_sha1": "0" * 40},
                                        opener=lambda *a, **k: _Response(blob))
        with pytest.raises(model_catalog.ChecksumMismatch):
            model_catalog.download_file(entry, opener=lambda *a, **k: _Response(blob + b" "))
    finally:
        model_catalog.configure(None)


# ---------------------------------------------------------------------------
# Kept, owed and searched
# ---------------------------------------------------------------------------

@pytest.fixture()
def indexed(tmp_path):
    conn = db.init_db(tmp_path / "index.db")
    for n, (kind, day, visibility) in enumerate([
            ("picture", "2026-10-01", 1), ("picture", "2026-10-03", 1), ("video", "2026-10-02", 1),
            ("audio", "2026-10-04", 1), ("picture", "2026-10-05", 2)]):
        conn.execute(
            "INSERT INTO assets(root, rel_path, folder, filename, ext, kind, size, mtime, thumb, "
            "date_key, visibility) VALUES('/lib', ?, '', ?, 'jpg', ?, 1, 0, ?, ?, ?)",
            (f"{n}.jpg", f"{n}.jpg", kind, f"t{n}", day, visibility))
    conn.commit()
    ids = [r[0] for r in conn.execute("SELECT id FROM assets ORDER BY id")]
    return conn, ids


def test_pictures_and_videos_are_owed_newest_first_and_hidden_ones_never(indexed):
    conn, ids = indexed
    owed = [r["id"] for r in descriptions.owed(conn, 1)]
    assert owed == [ids[1], ids[2], ids[0]], "no sound file, nothing hidden from AI"
    assert descriptions.count_owed(conn, 1) == 3
    page = descriptions.owed(conn, 1, limit=2)
    rest = descriptions.owed(conn, 1, limit=2, before=(page[-1]["date_key"], page[-1]["id"]))
    assert [r["id"] for r in page + rest] == owed, "read a page at a time, each once"


def test_a_description_is_kept_found_and_made_again_by_a_newer_model(indexed):
    conn, ids = indexed
    assert descriptions.store(conn, ids[0], "A grandmother lighting a lamp at a temple",
                              model="captions", version=1)
    assert descriptions.get(conn, ids[0]) == "A grandmother lighting a lamp at a temple"
    assert [r["id"] for r in descriptions.owed(conn, 1)] == [ids[1], ids[2]]
    assert [r["id"] for r in descriptions.owed(conn, 2)][-1] == ids[0]
    assert descriptions.matching_asset_ids(conn, "lamp grandmother") == [ids[0]]
    assert descriptions.matching_asset_ids(conn, "grand") == [ids[0]], "the start of a word"
    assert descriptions.matching_asset_ids(conn, "lamp beach") == []
    assert not descriptions.store(conn, ids[4], "hidden", model="captions", version=1), \
        "nothing written for an item hidden from AI"
    descriptions.store(conn, ids[0], "A cat on a sofa", model="captions", version=2)
    assert descriptions.matching_asset_ids(conn, "lamp") == [], "the index follows the text"
    conn.execute("DELETE FROM assets WHERE id=?", (ids[0],))
    conn.commit()
    assert descriptions.matching_asset_ids(conn, "cat") == [] and descriptions.count(conn) == 0


def test_a_picture_that_fails_twice_is_set_aside_until_a_newer_model(indexed):
    conn, ids = indexed
    assert not descriptions.fail(conn, ids[1], 1, "will not open")
    assert ids[1] in [r["id"] for r in descriptions.owed(conn, 1)], "tried again once"
    assert descriptions.fail(conn, ids[1], 1, "will not open")
    assert ids[1] not in [r["id"] for r in descriptions.owed(conn, 1)]
    assert ids[1] in [r["id"] for r in descriptions.owed(conn, 2)]
    assert descriptions.get(conn, ids[1]) is None


def test_hiding_an_item_takes_its_description_back(indexed):
    conn, ids = indexed
    descriptions.store(conn, ids[0], "A family at the beach", model="captions", version=1)
    conn.execute("UPDATE assets SET visibility=2 WHERE id=?", (ids[0],))
    conn.commit()
    assert db.forget_ai_reading(conn, ids=[ids[0]]) == 1
    assert descriptions.get(conn, ids[0]) is None
    assert descriptions.matching_asset_ids(conn, "beach") == []


# ---------------------------------------------------------------------------
# Describing in the background
# ---------------------------------------------------------------------------

def _describer(indexed, tmp_path, monkeypatch, *, ready=None):
    """A describer whose pictures are described by a stand-in for Apple's
    model, and the previews it was handed."""
    from ninaivu.runtime import apple as apple_ai
    conn, ids = indexed
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(exist_ok=True)
    for n in range(5):
        (thumbs / f"t{n}_640.webp").write_bytes(b"x")
    asked = []

    def describe(path):
        asked.append(Path(path).name)
        return "" if "t1_" in Path(path).name else f"photo {Path(path).name}"

    monkeypatch.setattr(apple_ai, "wanted", lambda: True)
    monkeypatch.setattr(apple_ai, "can", lambda what: what == "describe")
    monkeypatch.setattr(apple_ai, "describe", describe)
    if ready:
        monkeypatch.setattr(describer_mod, "ready", lambda: ready)
    cfg = SimpleNamespace(ai_runtime=True, thumbs_dir=thumbs, thumb_sizes=(256, 640),
                          thumb_format="WEBP")
    return Describer(cfg, lambda: conn, hold=lambda: None), asked


def test_every_picture_owed_is_described_from_its_preview(indexed, tmp_path, monkeypatch):
    conn, ids = indexed
    describer, asked = _describer(indexed, tmp_path, monkeypatch)
    state = describer.run()
    assert state["done"] == 2 and state["failed"] == 1 and state["owed"] == 1
    assert len(asked) == 3 and all(name.endswith("_640.webp") for name in asked)
    assert descriptions.get(conn, ids[0]) == "photo t0_640.webp"
    assert descriptions.get(conn, ids[2]) == "photo t2_640.webp"
    asked.clear()
    describer.run()
    assert asked == ["t1_640.webp"], "only the one that failed, once more"


def test_after_a_restart_the_count_carries_on_from_what_was_described(
        indexed, tmp_path, monkeypatch):
    from ninaivu.server import activity                        # noqa: PLC0415
    conn, ids = indexed
    describer, asked = _describer(indexed, tmp_path, monkeypatch)
    descriptions.store(conn, ids[0], "described before the restart",
                       model=describer_mod.APPLE_MODEL, version=describer_mod.version())
    seen = []
    services = SimpleNamespace(describer=describer)
    describer._hold = lambda: seen.append(activity._descriptions(services, None)) or None
    describer.run()
    assert seen[0]["detail"] == "1 of 3" and seen[0]["percent"] == 33, \
        "not 0 of 2: what was described before counts as done"
    assert len(asked) == 2, "the described one is not asked again"
    assert descriptions.get(conn, ids[0]) == "described before the restart"


def test_descriptions_florence_wrote_in_earlier_versions(indexed, tmp_path, monkeypatch):
    """Those stamped as Florence-2's own (11 and 12) are described again; those
    a library already has under Apple's stamp stay as they are."""
    conn, ids = indexed
    describer, asked = _describer(indexed, tmp_path, monkeypatch)
    descriptions.store(conn, ids[0], "by the large model", model="captions-large", version=12)
    descriptions.store(conn, ids[2], "kept", model="captions-large", version=19)
    describer.run()
    assert "t0_640.webp" in asked and "t2_640.webp" not in asked
    assert descriptions.get(conn, ids[0]) == "photo t0_640.webp"
    assert descriptions.get(conn, ids[2]) == "kept"


def test_not_ready_asks_nothing_and_says_why(indexed, tmp_path, monkeypatch):
    describer, asked = _describer(indexed, tmp_path, monkeypatch, ready="not on this Mac")
    assert describer.run()["message"] == "not on this Mac"
    assert asked == []


def test_switched_off_the_pass_stops(indexed, tmp_path, monkeypatch):
    describer, asked = _describer(indexed, tmp_path, monkeypatch)
    describer.cfg.ai_runtime = False
    describer.run()
    assert asked == []


# ---------------------------------------------------------------------------
# In the app
# ---------------------------------------------------------------------------

def test_a_description_is_searched_and_shown_to_who_may_open_the_photograph(as_family, people):
    found = as_family.get("/api/assets?plain=1").get_json()["items"]
    asset_id = found[0]["id"]
    assert as_family.get(f"/api/asset/{asset_id}").get_json()["description"] is None
    descriptions.store(people["conn"], asset_id, "Grandmother lighting a kuthuvilakku",
                       model="captions", version=1)
    hits = as_family.get("/api/assets?q=kuthuvilakku&plain=1").get_json()["items"]
    assert [i["id"] for i in hits] == [asset_id]
    assert as_family.get(f"/api/asset/{asset_id}").get_json()["description"] == \
        "Grandmother lighting a kuthuvilakku"


def test_the_drive_copy_of_the_index_carries_no_descriptions(scanned, tmp_path):
    import sqlite3
    import tarfile
    from ninaivu.cloud import index_copy
    cfg, conn, _ = scanned
    asset_id = conn.execute("SELECT id FROM assets LIMIT 1").fetchone()[0]
    descriptions.store(conn, asset_id, "Thatha reading the Hindu", model="captions", version=1)
    bundle = index_copy.make_bundle(cfg.state_dir, tmp_path / "out")
    with tarfile.open(bundle) as tar:
        member = next(n for n in tar.getnames() if n.endswith("index.db"))
        tar.extract(member, tmp_path / "x")
    index = next((tmp_path / "x").rglob("index.db"))
    copied = sqlite3.connect(str(index))
    assert copied.execute("SELECT COUNT(*) FROM descriptions").fetchone()[0] == 0
    copied.close()


def test_the_models_page_says_what_the_engine_does_with_them(as_admin):
    payload = as_admin.get("/api/admin/ai-models").get_json()
    ids = {m["id"] for m in payload["models"]}
    assert "siglip2" in ids
    assert not ids & {"captions", "captions-large", "search-onnx", "segmentation", "generative"}
    engine = payload["engine"]
    assert engine["enabled"] is False and engine["descriptions"]["made"] == 0


def test_a_download_cut_off_before_is_cleared_and_one_too_long_is_stopped(tmp_path):
    """Audit C-17 and C-34: partial downloads stayed for ever, and a download
    ran on past its pinned size until the checksum refused it."""
    import os
    import time
    model_catalog.configure(tmp_path / "models")
    try:
        blob = b"weights" * 10
        entry = {"url": "https://example.invalid/m.onnx", "name": "sub/m.onnx",
                 "folder": "pinned", "bytes": len(blob),
                 "sha256": hashlib.sha256(blob).hexdigest()}
        folder = model_catalog.file_path(entry).parent
        folder.mkdir(parents=True)
        stale, fresh = folder / ".m.onnx.abc.part", folder / ".m.onnx.def.part"
        other = folder / ".other.onnx.abc.part"
        for leftover in (stale, fresh, other):
            leftover.write_bytes(b"x")
        old = time.time() - model_catalog.PARTIAL_STALE_SECONDS - 60
        os.utime(stale, (old, old))
        os.utime(other, (old, old))
        model_catalog.download_file(entry, opener=lambda *a, **k: _Response(blob))
        assert not stale.exists(), "a cut-off download is cleared"
        assert fresh.exists(), "one still being written is left alone"
        assert other.exists(), "another file's is not this one's to clear"

        class Endless(_Response):
            reads = 0

            def read(self, size=-1):
                Endless.reads += 1
                return b"z" * 1024

        with pytest.raises(model_catalog.ChecksumMismatch, match="larger"):
            model_catalog.download_file(entry, opener=lambda *a, **k: Endless())
        assert Endless.reads <= 2
        assert sorted(p.name for p in folder.glob(".*.part")) == sorted([fresh.name, other.name])
    finally:
        model_catalog.configure(None)


def test_a_model_that_would_fill_the_disk_is_not_started(tmp_path, monkeypatch):
    """Audit C-34: no free-space check before a 7 GB download."""
    import collections
    model_catalog.configure(tmp_path / "models")
    try:
        blob = b"weights" * 10
        entry = {"url": "https://example.invalid/m.onnx", "name": "m.onnx",
                 "folder": "pinned", "bytes": len(blob),
                 "sha256": hashlib.sha256(blob).hexdigest()}
        usage = collections.namedtuple("usage", "total used free")
        monkeypatch.setattr(model_catalog.shutil, "disk_usage",
                            lambda path: usage(10, 10, model_catalog.KEEP_FREE_BYTES))
        opened = []
        with pytest.raises(OSError, match="not enough free space"):
            model_catalog.download_file(entry, opener=lambda *a, **k: opened.append(1))
        assert opened == []
    finally:
        model_catalog.configure(None)
