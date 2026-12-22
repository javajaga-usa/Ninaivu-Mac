"""Each person's portrait is the face Apple's Vision judges best
(media/clearest_face.py), and SigLIP 2 goes before Apple's labels in search."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from ninaivu import ai
from ninaivu.media import clearest_face
from ninaivu.models.faces.engine import apple_face_quality
from ninaivu.runtime import apple
from ninaivu.storage import db


@pytest.fixture()
def people(scanned):
    """Maya with three faces of falling quality, and a face nobody named."""
    cfg, conn, _ = scanned
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM assets WHERE kind='picture' AND visibility<2 ORDER BY id LIMIT 4")]
    assert len(ids) == 4
    conn.execute("INSERT INTO people_clusters(id, name, created_at) VALUES (1, 'Maya', 0)")
    faces = []
    for asset, person, quality in zip(ids, (1, 1, 1, None), (0.9, 0.6, 0.5, 0.8)):
        faces.append(conn.execute(
            "INSERT INTO faces(asset_id, person_id, source, bbox, landmarks, quality, embedding, "
            "created_at) VALUES (?,?,?,?,'[]',?,x'00',0)",
            (asset, person, "confirmed" if person else "none", json.dumps([4, 5, 60, 70]),
             quality)).lastrowid)
    conn.execute("UPDATE people_clusters SET cover_face_id=? WHERE id=1", (faces[0],))
    conn.commit()
    return cfg, conn, ids, faces


def _keeper(cfg, judge):
    return clearest_face.ClearestFace(cfg, lambda: db.connect(cfg.db_path), judge=judge)


def _cover(conn):
    return conn.execute("SELECT cover_face_id FROM people_clusters WHERE id=1").fetchone()[0]


def test_the_best_judged_face_becomes_the_portrait(people):
    cfg, conn, ids, faces = people
    names = {conn.execute("SELECT rel_path FROM assets WHERE id=?", (a,)).fetchone()[0]: score
             for a, score in zip(ids, (0.05, 0.95, 0.4))}
    asked = []

    def judge(path, rotation, boxes):
        asked.append(boxes)
        return [next(score for rel, score in names.items() if str(path).endswith(rel))]

    state = _keeper(cfg, judge).run()
    assert state["done"] == 3 and state["owed"] == 0, "the unnamed face is not judged"
    assert asked == [[(4.0, 5.0, 60.0, 70.0)]] * 3
    assert _cover(conn) == faces[1]
    rows = dict(conn.execute("SELECT id, portrait FROM faces").fetchall())
    assert rows[faces[1]] == apple_face_quality(0.6, 0.95) and rows[faces[3]] is None
    assert [r[0] for r in conn.execute("SELECT quality FROM faces ORDER BY id")] == [0.9, 0.6, 0.5, 0.8], \
        "how far a face is trusted for recognising somebody is not touched"
    assert _keeper(cfg, judge).run()["done"] == 0, "judged once"


def test_a_face_vision_gives_no_answer_for_is_not_asked_again(people):
    cfg, conn, _, faces = people
    keeper = _keeper(cfg, lambda *_: None)
    assert keeper.run()["done"] == 3
    assert keeper.run()["done"] == 0
    assert _cover(conn) == faces[0], "without scores the own quality decides, as before"


def test_a_library_that_is_away_is_asked_again_later(people):
    cfg, conn, _, _ = people
    conn.execute("UPDATE assets SET root='/nowhere/at/all'")
    conn.commit()
    state = _keeper(cfg, lambda *_: pytest.fail("nothing to open")).run()
    assert state["done"] == 0 and clearest_face.count_owed(conn) == 3


def test_a_judged_face_comes_before_one_that_is_not():
    judged = {"portrait": 0.2, "quality": 0.1}
    assert db.portrait_rank(judged) > db.portrait_rank({"portrait": None, "quality": 0.9})


def test_a_large_photograph_is_shrunk_and_its_boxes_with_it(monkeypatch, tmp_path):
    photo = tmp_path / "big.jpg"
    Image.new("RGB", (4800, 1200), (90, 120, 150)).save(photo)
    seen = {}

    def portraits(picture, boxes):
        import io
        seen["size"], seen["boxes"] = Image.open(io.BytesIO(picture)).size, boxes
        return [0.5]

    monkeypatch.setattr(apple, "portraits", portraits)
    assert clearest_face.look(photo, 0, [(100, 200, 300, 400)]) == [0.5]
    assert seen == {"size": (2400, 600), "boxes": [[50.0, 100.0, 150.0, 200.0]]}


def test_a_score_that_is_not_one_is_left_out(monkeypatch):
    monkeypatch.setattr(apple, "_ask", lambda op, **_: {"ok": True, "scores": [0.7, None, 5]})
    assert apple.portraits(b"x", [[0, 0, 1, 1]] * 3) == [0.7, None, None]
    assert apple.portraits(b"x", [[0, 0, 1, 1]]) is None


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swiftc"),
                    reason="needs a Mac with the Swift compiler")
def test_the_real_helper_judges_a_face(monkeypatch):
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(apple._cache_dir()))   # noqa: SLF001
    apple.reset()
    try:
        if not apple.can("portraits"):
            pytest.skip("the helper could not be built here")
        photo = Path(__file__).parent / "data/face.jpg"
        found = apple.faceprints(photo)
        assert found
        scores = apple.portraits(photo.read_bytes(), [face["bbox"] for face in found])
        assert scores and scores[0] is not None and 0 < scores[0] <= 1
    finally:
        apple.reset()


# -- search: the model before the labels --------------------------------------------

def _build(monkeypatch, tmp_path, *, ready, clip, made_by="", choice="clip"):
    monkeypatch.setattr(ai, "onnx_search_ready", lambda cfg: False)
    monkeypatch.setattr(ai, "apple_search_ready", lambda: True)
    monkeypatch.setattr(ai, "siglip2_ready", lambda cfg: ready)
    monkeypatch.setattr(ai, "index_search_model", lambda cfg: made_by)
    monkeypatch.setattr(ai, "clip_choice", lambda cfg: ("ViT-B-16-SigLIP2", "x"))
    monkeypatch.setattr(ai, "ClipEngine", clip)
    monkeypatch.setattr(ai, "_engine", None)
    try:
        return ai.build_engine(SimpleNamespace(ai_enabled=True, ai_engine=choice), force=True)
    finally:
        monkeypatch.setattr(ai, "_engine", None)


def _gone(*_, **__):
    raise OSError("the weights would not load")


def test_siglip_2_goes_before_apples_labels(monkeypatch, tmp_path):
    model = SimpleNamespace(model_id="ViT-B-16-SigLIP2/webli-squash", device="mps")
    assert _build(monkeypatch, tmp_path, ready=True, clip=lambda *a, **k: model) is model
    named = _build(monkeypatch, tmp_path, ready=True, clip=lambda *a, **k: model, choice="apple")
    assert isinstance(named, ai.AppleSearchEngine), "asked for by name, Apple's way is used"


def test_apples_labels_stand_in_when_the_model_will_not_load(monkeypatch, tmp_path):
    assert isinstance(_build(monkeypatch, tmp_path, ready=True, clip=_gone), ai.AppleSearchEngine)


def test_vectors_siglip_2_made_are_not_thrown_away_for_labels(monkeypatch, tmp_path):
    engine = _build(monkeypatch, tmp_path, ready=True, clip=_gone,
                    made_by="ViT-B-16-SigLIP2/webli-squash")
    assert isinstance(engine, ai.LightEngine)


# -- what is hidden from the family stays as it is ----------------------------------

@pytest.mark.parametrize("auto", [False, True])
def test_the_model_moves_no_photograph_in_or_out_of_the_explicit_ones_by_itself(scanned, auto):
    from ninaivu.media.scanner import Scanner
    cfg, conn, _ = scanned
    shown, hidden = [r[0] for r in conn.execute(
        "SELECT id FROM assets WHERE kind='picture' AND visibility<2 ORDER BY id LIMIT 2")]
    conn.execute("UPDATE assets SET nsfw=0, nsfw_source='auto' WHERE id=?", (shown,))
    conn.execute("UPDATE assets SET nsfw=1, nsfw_source='auto' WHERE id=?", (hidden,))
    conn.commit()
    assert cfg.nsfw_filter and not cfg.explicit_auto, "as shipped"
    cfg.explicit_auto = auto
    scores = {shown: 0.9, hidden: 0.0}
    scanner = Scanner(cfg)
    scanner.ai = SimpleNamespace(
        semantic=True, model_id="ViT-B-16-SigLIP2/webli-squash", sigmoid_scores=True,
        nsfw_threshold=0.01,
        analyse=lambda paths, **_: [{"tags": ["beach"], "nsfw_score": scores[int(p.name)]}
                                    for p in paths])
    scanner._tag_batch(conn, [(i, Path(str(i))) for i in scores])        # noqa: SLF001
    if not auto:
        scanner._judge_screens(conn, str(cfg.active_root))               # noqa: SLF001
    rows = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT id, nsfw, nsfw_score FROM assets WHERE id IN (?,?)", (shown, hidden))}
    assert rows == ({shown: (1, 0.9), hidden: (0, 0.0)} if auto
                    else {shown: (0, 0.9), hidden: (1, 0.0)}), "scored either way"
