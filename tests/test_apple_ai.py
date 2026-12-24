"""Apple's own on-device AI on the Mac (runtime/apple.py).

Vision reads the words in photographs and judges which frame of a burst is
the best; the on-device language model describes photographs. Each falls
back to the model Ninaivu always used when Apple's is not there. Most tests
here stand the helper in; the last few ask the real one, on a Mac with the
Swift compiler, and are skipped anywhere else.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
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

def test_apple_describes_and_is_stamped_above_earlier_models(monkeypatch):
    _stand_in(monkeypatch, describe=True)
    assert describer.ready() is None
    assert describer.model_in_use() == describer.APPLE_MODEL
    assert describer.version() == 19, "a library already described is not described again"


def test_nothing_is_described_without_it(monkeypatch):
    _stand_in(monkeypatch)
    assert describer.version() == 0 and describer.model_in_use() is None
    assert "Apple Intelligence" in describer.ready()


def test_a_pass_with_apple_stores_its_sentences(scanned, monkeypatch):
    cfg, conn, _ = scanned
    cfg.ai_runtime = True
    _stand_in(monkeypatch, describe=True)
    monkeypatch.setattr(apple, "describe", lambda path: "A blue square on a white wall.")
    from ninaivu.storage import descriptions
    worker = describer.Describer(cfg, lambda: db.connect(cfg.db_path))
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


# --- faces, by Vision --------------------------------------------------------------------------

_REAL_FACES = _REAL and (Path(__file__).resolve().parents[1] / "tests/data/face.jpg").is_file()
_FACE_JPG = Path(__file__).resolve().parents[1] / "tests/data/face.jpg"


@pytest.mark.skipif(not _REAL_FACES, reason="needs a Mac with the Swift compiler and a face to find")
def test_the_real_helper_finds_and_fingerprints_a_face(monkeypatch):
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(apple._cache_dir()))  # the real, shared cache
    if not apple.can("faces"):
        pytest.skip("the helper could not be built here")
    found = apple.faceprints(_FACE_JPG)
    assert found, "Vision found no face in tests/data/face.jpg"
    face = found[0]
    x, y, w, h = face["bbox"]
    assert min(w, h) > 16 and x >= -w * 0.25 and y >= -h * 0.25
    assert len(face["landmarks"]) == 5
    assert len(face["print"]) == face["print_count"] * 4 == 768 * 4
    assert face["crop_png"][:4] == b"\x89PNG"


@pytest.mark.skipif(not _REAL_FACES, reason="needs a Mac with the Swift compiler")
def test_the_real_helper_fingerprints_a_whole_picture(monkeypatch):
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(apple._cache_dir()))
    if not apple.can("prints"):
        pytest.skip("the helper could not be built here")
    one = apple.fingerprint(_FACE_JPG)
    two = apple.fingerprint(_FACE_JPG)
    assert one and two and len(one) == 768 * 4
    a = np.frombuffer(one, dtype="float32")
    b = np.frombuffer(two, dtype="float32")
    assert float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))) > 0.99


def test_the_vision_face_choice_needs_no_models(tmp_path, monkeypatch):
    """``face_model = "vision"`` finds faces with nothing downloaded and no
    ONNX Runtime: the engine says it is Vision's, and its rows carry Vision's
    model id and the 768 it fingerprints faces with."""
    from ninaivu.models.faces import engine as faces_mod
    from ninaivu.media import facematch
    monkeypatch.setenv(apple.SWITCH, "1")
    apple.reset()
    monkeypatch.setattr(apple, "wanted", lambda: True)
    monkeypatch.setattr(apple, "can", lambda what: what == "faces")
    import io
    rng = np.random.default_rng(7)
    crop = io.BytesIO()
    Image.fromarray(rng.integers(0, 255, (112, 112, 3), dtype=np.uint8)).save(crop, "PNG")
    monkeypatch.setattr(apple, "faceprints", lambda **_: [{
        "bbox": [10.0, 20.0, 100.0, 100.0],
        "landmarks": [[40.0, 40.0]] * 5,
        "confidence": 0.99,
        "print": rng.standard_normal(768).astype("float32").tobytes(),
        "print_count": 768,
        "crop_png": crop.getvalue(),
    }])
    engine = faces_mod.FaceEngine(tmp_path, model="vision")
    assert engine.available
    assert engine.model_id == faces_mod.VISION_MODEL_ID
    assert engine.embed_dim == 768
    assert facematch.thresholds_for(engine.model_id) is facematch.VISION
    found = engine.detect(np.zeros((200, 200, 3), dtype="uint8"))
    assert len(found) == 1
    assert found[0].bbox == (10, 20, 100, 100)
    assert found[0].embedding.shape == (768,)


# --- search by description, on Apple's own frameworks ------------------------------------------

def test_apple_search_is_ready_only_with_both_halves(monkeypatch):
    """Vision labels the photographs; Natural Language reads the question. A
    Mac with only one of the two cannot search by description."""
    from ninaivu import ai
    _stand_in(monkeypatch, see=True, embed=True)
    assert ai.apple_search_ready()
    _stand_in(monkeypatch, see=True, embed=False)
    assert not ai.apple_search_ready()
    _stand_in(monkeypatch, see=False, embed=True)
    assert not ai.apple_search_ready()


def test_the_apple_engine_is_chosen_when_no_model_can_run(monkeypatch):
    """No onnxruntime for Python 3.15 and no torch: the Apple engine is what
    ``clip`` resolves to, and its vectors carry its own model id."""
    from ninaivu import ai
    monkeypatch.setattr(ai, "siglip2_ready", lambda cfg: False)
    monkeypatch.setattr(ai, "apple_search_ready", lambda: True)
    monkeypatch.setattr(ai, "ClipEngine", lambda *a, **k: pytest.fail("torch was not needed"))
    monkeypatch.setattr(ai, "_engine", None)
    try:
        engine = ai.build_engine(SimpleNamespace(ai_enabled=True, ai_engine="clip"), force=True)
        assert isinstance(engine, ai.AppleSearchEngine)
        assert engine.semantic and engine.model_id == "vision/nl-v1"
    finally:
        monkeypatch.setattr(ai, "_engine", None)


def test_the_apple_engine_tags_and_vectors_a_photograph(monkeypatch):
    """The whole contract the scanner uses: tags, a caption, and a 512-wide
    unit vector per photograph, with the question's vector in the same space."""
    from ninaivu import ai
    from ninaivu.runtime import apple as apple_mod
    monkeypatch.setenv(apple_mod.SWITCH, "1")
    apple_mod.reset()
    _stand_in(monkeypatch, see=True, embed=True)
    monkeypatch.setattr(apple_mod, "see",
                        lambda path, **_: [("beach", 0.9), ("ocean", 0.8), ("noise", 0.01)])
    monkeypatch.setattr(apple_mod, "embed",
                        lambda texts: [[float(len(t)), 1.0] for t in texts])
    engine = ai.AppleSearchEngine()
    results = engine.analyse([Path("/nowhere.jpg")])
    assert results[0]["tags"] == ["beach", "ocean"]
    assert results[0]["caption"] == "beach, ocean"
    vector = np.frombuffer(results[0]["embedding"], dtype="float32")
    assert len(vector) == 2
    assert abs(float(np.linalg.norm(vector)) - 1.0) < 1e-5
    # A label already asked about is not asked again...
    monkeypatch.setattr(apple_mod, "embed", lambda texts: pytest.fail(f"asked again: {texts}"))
    again = engine.analyse([Path("/nowhere.jpg")])[0]["embedding"]
    assert again == results[0]["embedding"]
    # ...and with no sentence vectors at all, a new engine gives no vector.
    monkeypatch.setattr(apple_mod, "embed", lambda texts: None)
    assert ai.AppleSearchEngine().analyse([Path("/nowhere.jpg")])[0]["embedding"] is None


def test_the_apple_engine_looks_at_photographs_side_by_side(monkeypatch):
    """A batch goes to Vision several photographs at once, one per helper
    process, and the answers come back in the batch's own order."""
    import threading
    import time
    from ninaivu import ai
    from ninaivu.runtime import apple as apple_mod
    monkeypatch.setenv(apple_mod.SWITCH, "1")
    apple_mod.reset()
    _stand_in(monkeypatch, see=True, embed=True)
    monkeypatch.setattr(apple_mod, "POOL", 4)
    lock, busy, most = threading.Lock(), [0], [0]

    def see(path, **_):
        with lock:
            busy[0] += 1
            most[0] = max(most[0], busy[0])
        time.sleep(0.05)
        with lock:
            busy[0] -= 1
        return [(Path(path).stem, 0.9)]

    monkeypatch.setattr(apple_mod, "see", see)
    monkeypatch.setattr(apple_mod, "fingerprint", lambda *_a, **_k: None)
    monkeypatch.setattr(apple_mod, "embed",
                        lambda texts: [[float(len(t)), 1.0] for t in texts])
    paths = [Path(f"/nowhere/p{i}.jpg") for i in range(12)]
    results = ai.AppleSearchEngine().analyse(paths)
    assert [r["tags"] for r in results] == [[f"p{i}"] for i in range(12)]
    assert most[0] == 4


def test_the_vision_helpers_are_sized_from_the_machine():
    """Two helpers at least, eight at most, one per three cores between: the
    M5 Max's 18 cores get six, where the Neural Engine was measured to be full."""
    from ninaivu.runtime import apple as apple_mod
    assert 2 <= apple_mod.POOL <= 8
    assert apple_mod.parallel() == apple_mod.POOL


_REAL_SEARCH = _REAL and (Path(__file__).resolve().parents[1] / "tests/data/face.jpg").is_file()


@pytest.mark.skipif(not _REAL_SEARCH, reason="needs a Mac with the Swift compiler")
def test_the_real_helper_searches_by_description(monkeypatch):
    """The real thing, end to end: a photograph is labelled by Vision, its
    vector and a question's vector meet in Natural Language's space, and the
    question that means the photograph scores above the one that does not."""
    from ninaivu import ai
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(apple._cache_dir()))  # the real, shared cache
    if not ai.apple_search_ready():
        pytest.skip("the helper could not be built here")
    engine = ai.AppleSearchEngine()
    face = Path(__file__).resolve().parents[1] / "tests/data/face.jpg"
    results = engine.analyse([face])
    assert results[0]["tags"], "Vision labelled nothing"
    assert results[0]["embedding"] is not None
    near = engine.encode_text("a photograph of a person")
    far = engine.encode_text("a night-time city street")
    assert near is not None and far is not None
    vector = np.frombuffer(results[0]["embedding"], dtype="float32")
    assert float(near @ vector) > float(far @ vector)


# --- HEIC and RAW, by Image I/O ----------------------------------------------------------------

def test_an_heic_goes_by_the_macs_own_reader_when_apple_is_there(monkeypatch, tmp_path):
    """The wiring: with Image I/O available the HEIC is read by it — the
    photograph's own size is kept — and without it the same file still opens
    by the helper library, exactly as before."""
    from ninaivu.media import media
    import pillow_heif  # noqa: PLC0415 - registered by the import above
    heic = tmp_path / "phone.heic"
    Image.new("RGB", (64, 48), (200, 30, 30)).save(heic, "HEIF")

    _stand_in(monkeypatch, picture=True)
    made = []

    def fake_picture(path, out, *, edge):
        made.append((str(path), edge))
        Image.new("RGB", (32, 32), (0, 0, 200)).save(out, "PNG")
        return (64, 48)

    monkeypatch.setattr(apple, "picture", fake_picture)
    img, (width, height) = media.open_for_index(heic, edge=32)
    assert made and made[0] == (str(heic), 32)
    assert img.size == (32, 32) and (width, height) == (64, 48)
    assert img.info[media.FULL_SIZE] == (64, 48)
    # It is Image I/O's picture that is read back, not the HEIC's own.
    assert img.convert("RGB").getpixel((0, 0)) == (0, 0, 200)

    # Without Apple's AI the helper library reads it, as it always did.
    _stand_in(monkeypatch)
    img, (width, height) = media.open_for_index(heic, edge=32)
    assert img is not None and (width, height) == (64, 48)
    assert pillow_heif is not None


def test_a_raw_with_no_preview_is_developed_by_image_io(monkeypatch, tmp_path):
    """A RAW whose preview is too small to show is developed by Image I/O
    where rawpy is not installed — the route that makes RAW work at all on
    this Python. The file here is an HEIC wearing a RAW's extension: Image
    I/O decides by content, not by name, which is how a camera RAW is read
    too."""
    from ninaivu.media import media
    raw = tmp_path / "camera.nef"
    Image.new("RGB", (64, 48), (10, 200, 10)).save(raw, "HEIF")
    assert media.is_raw(raw) and not media.embedded_jpeg(raw)

    _stand_in(monkeypatch, picture=True)
    monkeypatch.setattr(apple, "picture",
                        lambda path, out, *, edge: Image.new("RGB", (8, 8)).save(out) or (64, 48))
    img = media.open_raw(raw)
    assert img is not None and img.info[media.FULL_SIZE] == (64, 48)

    # And with Image I/O away, open_raw falls back as it always did.
    _stand_in(monkeypatch)
    assert media.open_raw(raw) is None


@pytest.mark.skipif(not _REAL, reason="needs a Mac with the Swift compiler")
def test_the_real_helper_reads_an_heic_by_image_io(monkeypatch, tmp_path):
    """The real thing: an HEIC is read by Image I/O, at the size asked for,
    and stands upright for the face pass and the browser alike."""
    from ninaivu.media import media
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(apple._cache_dir()))  # the real, shared cache
    if not apple.can("picture"):
        pytest.skip("the helper could not be built here")
    heic = tmp_path / "phone.heic"
    Image.new("RGB", (640, 480), (200, 30, 30)).save(heic, "HEIF")
    img, full = media._imageio_open(heic, edge=160)
    assert img is not None and full == (640, 480)
    assert max(img.size) <= 640 and min(img.size) >= 160
    upright = media._open_oriented(heic)
    assert upright is not None and max(upright.size) <= 640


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
    for name in ("requirements-ai-local.txt", "requirements-ocr.txt"):
        line = next(row for row in (root / name).read_text().splitlines() if row.startswith("onnxruntime>"))
        assert "python_version < '3.15'" in line, name


# --- the foreground, for the Playground's background tools --------------------------------------

def _png(size=(40, 30)) -> bytes:
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, (90, 120, 200)).save(out, "PNG")
    return out.getvalue()


def test_the_background_tools_use_the_macs_own_mask(monkeypatch):
    import io
    from PIL import Image
    from ninaivu.media import segmentation
    from ninaivu.runtime import apple as apple_ai
    _stand_in(monkeypatch)
    assert not segmentation.available()
    with pytest.raises(RuntimeError, match="cannot lift"):
        segmentation.mask(_png())
    _stand_in(monkeypatch, mask=True)
    assert segmentation.available()
    answer = io.BytesIO()
    Image.new("L", (20, 15), 255).save(answer, "PNG")
    monkeypatch.setattr(apple_ai, "mask", lambda png: answer.getvalue())
    with Image.open(io.BytesIO(segmentation.mask(_png()))) as mask:
        assert mask.mode == "L" and mask.size == (40, 30), "as large as the photograph"


def test_a_photograph_with_nobody_in_front_is_said_to_have_none(monkeypatch):
    from PIL import Image
    from ninaivu.api import api_portrait
    from ninaivu.media import segmentation
    from ninaivu.runtime import apple as apple_ai
    _stand_in(monkeypatch, mask=True)
    monkeypatch.setattr(apple_ai, "mask", lambda png: b"")
    with pytest.raises(ValueError, match="Nobody stands out"):
        segmentation.mask(_png())
    assert api_portrait._foreground_of(Image.new("RGB", (40, 30)))() is None, "no help for the hair"
    monkeypatch.setattr(apple_ai, "mask", lambda png: None)
    with pytest.raises(RuntimeError, match="could not read"):
        segmentation.mask(_png())
