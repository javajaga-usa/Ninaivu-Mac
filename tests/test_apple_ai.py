"""Apple's own on-device AI on the Spectrum edition's Mac (runtime/apple.py).

Vision reads the words in photographs and judges which frame of a burst is
the best; the on-device language model describes photographs. Each falls
back to the model Ninaivu always used when Apple's is not there. Most tests
here stand the helper in; the last few ask the real one, on a Mac with the
Swift compiler, and are skipped anywhere else.
"""
from __future__ import annotations

import shutil
import sys

import pytest
from PIL import Image, ImageDraw, ImageFont

from ninaivu.media import best_shot, ocr
from ninaivu.runtime import apple, describer
from ninaivu.storage import db
from ninaivu.features.stacks import storage as stacks


@pytest.fixture(autouse=True)
def _fresh_helper():
    apple.reset()
    yield
    apple.reset()


def _stand_in(monkeypatch, **can):
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setattr(apple, "wanted", lambda: True)
    monkeypatch.setattr(apple, "can", lambda what: bool(can.get(what)))


# --- switched off --------------------------------------------------------------------------

def test_the_switch_keeps_it_out(monkeypatch):
    monkeypatch.setenv(apple.SWITCH, "0")
    assert not apple.wanted()
    assert apple.read_text("/nope.jpg") is None
    assert not apple.can("describe")
    assert ocr.version() == ocr.OCR_VERSION


def test_never_off_a_mac(monkeypatch):
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setattr(sys, "platform", "linux")
    assert not apple.wanted()


# --- reading text ----------------------------------------------------------------------------

def test_vision_reads_first_and_the_index_is_stamped_for_it(monkeypatch, tmp_path):
    _stand_in(monkeypatch, text=True)
    monkeypatch.setattr(apple, "read_text", lambda path: [("CHENNAI CENTRAL", 0.98), ("leaf", 0.2)])
    picture = tmp_path / "sign.png"
    Image.new("RGB", (40, 20)).save(picture)
    got = ocr.read(picture)
    assert got["text"] == "CHENNAI CENTRAL"            # the doubtful line is dropped as before
    assert ocr.version() == ocr.VISION_VERSION > ocr.OCR_VERSION
    assert ocr.available()


def test_an_image_in_memory_is_handed_to_vision_as_a_file(monkeypatch):
    _stand_in(monkeypatch, text=True)
    seen = []
    monkeypatch.setattr(apple, "read_text", lambda path: seen.append(str(path)) or [("Hi", 0.9)])
    assert ocr.read(Image.new("RGB", (3000, 100)))["text"] == "Hi"
    assert seen and seen[0].endswith(".png")


def test_pp_ocr_reads_when_vision_gives_no_answer(monkeypatch, tmp_path):
    _stand_in(monkeypatch, text=True)
    monkeypatch.setattr(apple, "read_text", lambda path: None)
    monkeypatch.setattr(ocr, "_own_engine", lambda: None)
    monkeypatch.setattr(ocr, "engine", lambda: (lambda array: [[None, "From PP-OCR", 0.9]]))
    picture = tmp_path / "sign.png"
    Image.new("RGB", (40, 20)).save(picture)
    assert ocr.read(picture)["text"] == "From PP-OCR"


# --- the best frame ------------------------------------------------------------------------------

def _frame(aid, sharpness, looks=None):
    return {"id": aid, "sharpness": sharpness, "looks": looks, "width": 10, "height": 10, "size": 1}


def test_the_best_looking_frame_is_on_top_when_every_frame_was_judged():
    assert db.best_of([_frame(1, 90, -0.2), _frame(2, 10, 0.6), _frame(3, 50, 0.1)]) == 2


def test_frames_judged_alike_are_told_apart_by_sharpness():
    assert db.best_of([_frame(1, 90, 0.52), _frame(2, 10, 0.48)]) == 1


def test_a_partly_judged_burst_is_picked_by_sharpness():
    assert db.best_of([_frame(1, 90, None), _frame(2, 10, 0.9)]) == 1


def test_a_favourite_still_wins():
    favourite = dict(_frame(1, 1, -0.9), favorite=1)
    assert db.best_of([favourite, _frame(2, 99, 0.9)]) == 1


def test_burst_frames_are_judged_and_the_stacks_built_again(scanned):
    cfg, conn, _ = scanned
    grouped = [r[0] for r in conn.execute(
        "SELECT id FROM assets WHERE dup_group IS NOT NULL AND kind='picture'")]
    assert len(grouped) >= 2                            # shot0 and its copy
    db.set_meta(conn, stacks.BUILT_KEY, "7")
    conn.commit()
    judged = []
    keeper = best_shot.BestShot(cfg, lambda: db.connect(cfg.db_path),
                                judge=lambda path: judged.append(path) or 0.4)
    state = keeper.run()
    assert state["done"] == len(grouped) and state["owed"] == 0
    assert all(path.endswith((".webp", ".jpg")) for path in judged)
    looks = {r[0]: r[1] for r in conn.execute("SELECT id, looks FROM assets WHERE looks IS NOT NULL")}
    assert set(looks) == set(grouped) and set(looks.values()) == {0.4}
    assert not db.get_meta(conn, stacks.BUILT_KEY)
    # Judged once: nothing is owed on the next pass.
    assert keeper.run()["done"] == 0


# --- descriptions -------------------------------------------------------------------------------

def test_apple_describes_and_is_stamped_above_florence(monkeypatch):
    _stand_in(monkeypatch, describe=True)
    from ninaivu.runtime import florence
    assert describer.ready() is None
    assert describer.model_in_use() == describer.APPLE_MODEL
    assert describer.version() > florence.version_of("captions-large")


def test_florence_describes_without_it(monkeypatch):
    _stand_in(monkeypatch)
    from ninaivu.runtime import florence
    assert describer.version() == florence.version()
    assert describer.model_in_use() == florence.chosen_model()


def test_a_pass_with_apple_stores_its_sentences(scanned, monkeypatch):
    cfg, conn, _ = scanned
    cfg.ai_runtime = True
    _stand_in(monkeypatch, describe=True)
    monkeypatch.setattr(apple, "describe", lambda path: "A blue square on a white wall.")
    from ninaivu.storage import descriptions
    worker = describer.Describer(cfg, lambda: db.connect(cfg.db_path), host=lambda: None)
    state = worker.run()
    assert state["done"] >= 1 and state["failed"] == 0
    assert descriptions.count_owed(conn, describer.version()) == 0
    row = conn.execute("SELECT text, model FROM descriptions WHERE text != '' LIMIT 1").fetchone()
    assert tuple(row) == ("A blue square on a white wall.", describer.APPLE_MODEL)


# --- the real helper, on a Mac ----------------------------------------------------------------------

_REAL = sys.platform == "darwin" and bool(shutil.which("swiftc") or shutil.which("xcrun"))


@pytest.mark.skipif(not _REAL, reason="Apple's AI needs a Mac with the Swift compiler")
def test_the_real_helper_reads_a_sign(monkeypatch, tmp_path):
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(apple._cache_dir()))  # the real, shared cache
    picture = tmp_path / "sign.png"
    image = Image.new("RGB", (900, 200), (250, 250, 245))
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 80)
    except OSError:
        pytest.skip("no Arial to draw the sign with")
    ImageDraw.Draw(image).text((30, 50), "PLATFORM 4", fill=(10, 10, 10), font=font)
    image.save(picture)
    if not apple.can("text"):
        pytest.skip("the helper could not be built here")
    lines = apple.read_text(picture)
    assert lines and "PLATFORM 4" in " ".join(text for text, _ in lines).upper()
    score = apple.looks(picture)
    assert score is not None and -1.0 <= score <= 1.0


def test_on_python_3_15_onnxruntime_is_waited_for_not_installed(monkeypatch):
    """No onnxruntime for 3.15 yet: the requirement files leave it out there,
    and the AI models page says so instead of an install command that fails."""
    from pathlib import Path
    from ninaivu.api import ai_models_api
    monkeypatch.setattr(ai_models_api.sys, "version_info", (3, 15, 3))
    assert "Python 3.15" in ai_models_api.install_hint("onnxruntime")
    assert ai_models_api.install_hint("torch") == ai_models_api.INSTALL_HINTS["torch"]
    monkeypatch.setattr(ai_models_api.sys, "version_info", (3, 14, 8))
    assert ai_models_api.install_hint("onnxruntime") == ai_models_api.INSTALL_HINTS["onnxruntime"]
    root = Path(__file__).resolve().parents[1] / "requirements"
    for name in ("requirements-ai-local.txt", "requirements-ai-segmentation.txt",
                 "requirements-image-engine.txt", "requirements-ocr.txt"):
        line = next(row for row in (root / name).read_text().splitlines() if row.startswith("onnxruntime>"))
        assert "python_version < '3.15'" in line, name
