"""SigLIP 2 on Core ML (`runtime/siglip.py`), without PyTorch.

A model of the same shape in miniature, with made-up weights, is written out,
run and checked against the same arithmetic done by hand in NumPy. With the
real model and PyTorch on this computer the two are compared as well.
"""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from ninaivu import ai
from ninaivu.media import model_catalog
from ninaivu.runtime import coreml_program as cp, siglip
from ninaivu.storage import db
from test_coreml_net import core_ml, some  # noqa: F401 - core_ml is a fixture

DATA = Path(__file__).parent / "data"
LETTERS = {"<pad>": 0, "<eos>": 1, "\u2581": 2, "a": 3, "b": 4, "c": 5, "ab": 6, "abc": 7,
           "\u2581a": 8, "bc": 9, **{f"<0x{n:02X}>": 10 + n for n in range(256)}}
MERGES = [["a", "b"], ["b", "c"], ["ab", "c"], ["\u2581", "a"]]


# -- a small model of the same make ---------------------------------------------

def _layer(name, first, second, qkv, out, wider, narrower, w):
    return {f"{name}.{first}.weight": some(w), f"{name}.{first}.bias": some(w),
            f"{name}.{second}.weight": some(w), f"{name}.{second}.bias": some(w),
            f"{name}.{qkv}weight": some(3 * w, w), f"{name}.{qkv}bias": some(3 * w),
            f"{name}.{out}.weight": some(w, w), f"{name}.{out}.bias": some(w),
            f"{name}.{wider}.weight": some(4 * w, w), f"{name}.{wider}.bias": some(4 * w),
            f"{name}.{narrower}.weight": some(w, 4 * w), f"{name}.{narrower}.bias": some(w)}


@pytest.fixture
def small(tmp_path, monkeypatch):
    """The folder of a model 8 wide with two heads and two layers, and its weights."""
    for name, value in {"SIDE": 8, "PATCH": 4, "SQUARES": 4, "WIDTH": 8, "HEADS": 2, "LAYERS": 2,
                        "LENGTH": 6, "BATCH": 3}.items():
        monkeypatch.setattr(siglip, name, value)
    monkeypatch.setattr(cp, "_folder", lambda: tmp_path / "cache")
    w = 8
    tables = {"logit_scale": np.array(math.log(50), "float32"), "logit_bias": np.array(-9, "float32"),
              "text.token_embedding.weight": some(len(LETTERS), w),
              "text.positional_embedding": some(6, w),
              "text.ln_final.weight": some(w), "text.ln_final.bias": some(w),
              "text.text_projection.weight": some(w, w), "text.text_projection.bias": some(w),
              "visual.trunk.patch_embed.proj.weight": some(w, 3, 4, 4),
              "visual.trunk.patch_embed.proj.bias": some(w), "visual.trunk.pos_embed": some(1, 4, w),
              "visual.trunk.norm.weight": some(w), "visual.trunk.norm.bias": some(w)}
    for at in range(2):
        tables |= _layer(f"text.transformer.resblocks.{at}", "ln_1", "ln_2", "attn.in_proj_",
                         "attn.out_proj", "mlp.c_fc", "mlp.c_proj", w)
        tables |= _layer(f"visual.trunk.blocks.{at}", "norm1", "norm2", "attn.qkv.", "attn.proj",
                         "mlp.fc1", "mlp.fc2", w)
    pool = "visual.trunk.attn_pool"
    tables |= {f"{pool}.latent": some(1, 1, w), f"{pool}.q.weight": some(w, w), f"{pool}.q.bias": some(w),
               f"{pool}.kv.weight": some(2 * w, w), f"{pool}.kv.bias": some(2 * w),
               f"{pool}.proj.weight": some(w, w), f"{pool}.proj.bias": some(w),
               f"{pool}.norm.weight": some(w), f"{pool}.norm.bias": some(w),
               f"{pool}.mlp.fc1.weight": some(4 * w, w), f"{pool}.mlp.fc1.bias": some(4 * w),
               f"{pool}.mlp.fc2.weight": some(w, 4 * w), f"{pool}.mlp.fc2.bias": some(w)}
    folder, told, held = tmp_path / "siglip2", {"__metadata__": {}}, b""
    for name, table in tables.items():
        told[name] = {"dtype": "F32", "shape": list(table.shape),
                      "data_offsets": [len(held), len(held) + table.nbytes]}
        held += table.tobytes()
    head = json.dumps(told).encode()
    folder.mkdir()
    (folder / siglip.WEIGHTS).write_bytes(struct.pack("<Q", len(head)) + head + held)
    (folder / siglip.TOKENIZER).write_text(json.dumps(
        {"model": {"type": "BPE", "byte_fallback": True, "vocab": LETTERS, "merges": MERGES}}))
    return folder, {name: table.astype("float64") for name, table in tables.items()}


def _norm(x, t, name):
    x = x - x.mean(-1, keepdims=True)
    return x / np.sqrt((x * x).mean(-1, keepdims=True) + 1e-6) * t[f"{name}.weight"] + t[f"{name}.bias"]


def _times(x, t, name):
    return x @ t[f"{name}weight"].T + t[f"{name}bias"]


def _attend(q, k, v):
    def heads(x):
        return x.reshape(len(x), -1, 2, 4).transpose(0, 2, 1, 3)
    scores = heads(q) @ heads(k).transpose(0, 1, 3, 2) / 2        # the root of 4 values a head
    odds = np.exp(scores - scores.max(-1, keepdims=True))
    out = odds / odds.sum(-1, keepdims=True) @ heads(v)
    return out.transpose(0, 2, 1, 3).reshape(len(q), -1, 8)


def _exact(x):
    return x * 0.5 * (1 + np.vectorize(math.erf)(x / math.sqrt(2)))


def _tanh(x):
    return x * 0.5 * (1 + np.tanh(math.sqrt(2 / math.pi) * (x + 0.044715 * x ** 3)))


def _block(x, t, name, parts, gelu):
    first, second, qkv, out, wider, narrower = (f"{name}.{part}" for part in parts)
    x = x + _times(_attend(*np.split(_times(_norm(x, t, first), t, qkv), 3, axis=-1)), t, out)
    return x + _times(gelu(_times(_norm(x, t, second), t, wider)), t, narrower)


def _unit(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


# -- run on a Mac -----------------------------------------------------------------

def test_a_sentence_gives_the_vector_worked_out_by_hand(small, core_ml):  # noqa: F811
    folder, t = small
    texts = ["abc", "b a", "", "cab"]                      # more than one round of three
    x = t["text.token_embedding.weight"][siglip.Words(folder / siglip.TOKENIZER)(texts)]
    x = x + t["text.positional_embedding"]
    for at in range(2):
        x = _block(x, t, f"text.transformer.resblocks.{at}",
                   ("ln_1", "ln_2", "attn.in_proj_", "attn.out_proj.", "mlp.c_fc.", "mlp.c_proj."), _tanh)
    want = _unit(_times(_norm(x, t, "text.ln_final")[:, -1], t, "text.text_projection."))
    got = siglip.SigLip(folder).sentences(texts)
    assert got.dtype == np.float32 and np.allclose(got, want, atol=1e-4)


def test_a_picture_gives_the_vector_worked_out_by_hand(small, core_ml):  # noqa: F811
    folder, t = small
    pictures = some(4, 3, 8, 8)
    cut = pictures.reshape(4, 3, 2, 4, 2, 4).transpose(0, 2, 4, 1, 3, 5).reshape(4, 4, -1)
    x = (cut @ t["visual.trunk.patch_embed.proj.weight"].reshape(8, -1).T
         + t["visual.trunk.patch_embed.proj.bias"] + t["visual.trunk.pos_embed"])
    for at in range(2):
        x = _block(x, t, f"visual.trunk.blocks.{at}",
                   ("norm1", "norm2", "attn.qkv.", "attn.proj.", "mlp.fc1.", "mlp.fc2."), _exact)
    x, pool = _norm(x, t, "visual.trunk.norm"), "visual.trunk.attn_pool"
    q = np.repeat(_times(t[f"{pool}.latent"], t, f"{pool}.q."), 4, axis=0)
    x = _times(_attend(q, *np.split(_times(x, t, f"{pool}.kv."), 2, axis=-1)), t, f"{pool}.proj.")
    x = x + _times(_exact(_times(_norm(x, t, f"{pool}.norm"), t, f"{pool}.mlp.fc1.")), t, f"{pool}.mlp.fc2.")
    model = siglip.SigLip(folder)
    assert np.allclose(model.pictures(pictures), _unit(x[:, 0]), atol=1e-4)
    assert model.scale == pytest.approx(50) and model.bias == -9
    assert model.pictures(pictures[:0]).shape == (0, 8)


# -- with no Mac needed -------------------------------------------------------------

def test_weights_of_another_kind_are_refused(small, tmp_path):
    folder, _ = small
    source = folder / siglip.WEIGHTS
    source.write_bytes(source.read_bytes().replace(b"text.ln_final.bias", b"text.ln_other.bias"))
    half = siglip.Half.__new__(siglip.Half)
    half.source, half.half, half.shapes = source, "sentence", {"sentence": (3, 6, 8)}
    with pytest.raises(cp.Unsupported, match="text.ln_final.bias"):
        half._write(tmp_path / "p")


def test_words_are_cut_as_the_tokenizer_file_says(small):
    words = siglip.Words(small[0] / siglip.TOKENIZER)
    assert words.cut("abc") == [7], "ab joins before bc, as it comes first in the file"
    assert words.cut("bc a") == [9, 8]
    assert words.cut("\u0b85") == [10 + n for n in "\u0b85".encode()], "a letter it lacks, by its bytes"
    assert words(["abc", "c" * 50]).tolist() == [[7, 1, 0, 0, 0, 0], [5, 5, 5, 5, 5, 1]]


@pytest.mark.parametrize("typed, read", [
    ("Amma\u2019s  Birthday, 2019!", "ammas birthday 2019"), ("red_car", "red car"),
    ("a wedding &amp; party", "a wedding party"), ("cafe\u0301", "caf\u00e9"),
    ("\ufb01re \uff21\uff22", "fire ab"), (" ", ""),
])
def test_a_question_is_read_as_the_model_was_trained_to(typed, read):
    assert siglip.plain(typed) == read


# -- the engine that is chosen ------------------------------------------------------

@pytest.fixture
def downloaded(tmp_path, monkeypatch):
    """SigLIP 2 downloaded, none of its packages here, and an index it made."""
    monkeypatch.setattr(model_catalog, "installed", lambda name: name == "siglip2")
    monkeypatch.setattr(model_catalog, "packages_not_here", lambda name: ["torch", "open_clip"])
    monkeypatch.setattr(ai, "_engine", None)
    conn = db.init_db(tmp_path / "index.db")
    db.set_meta(conn, "ai_model_id", "ViT-B-16-SigLIP2/webli-squash")
    conn.commit()
    return SimpleNamespace(ai_engine="clip", ai_enabled=True, clip_model="auto", clip_pretrained="",
                           ai_gpu=True, db_path=tmp_path / "index.db")


def test_the_app_searches_without_pytorch(downloaded, monkeypatch):
    class Model:
        scale, bias = 112.0, -16.0

        def __init__(self, folder, gpu):
            assert folder == model_catalog.models_root() / "siglip2" and gpu

        def sentences(self, texts):
            return siglip._unit(np.array([[len(t), 1.0] for t in texts]))

    monkeypatch.setattr(cp, "ready", lambda: True)
    monkeypatch.setattr(siglip, "SigLip", Model)
    monkeypatch.setattr(ai, "ClipEngine", lambda *a, **k: pytest.fail("PyTorch was asked"))
    engine = ai.build_engine(downloaded)
    assert engine.model_id == "ViT-B-16-SigLIP2/webli-squash", "the vectors in the index are its own"
    assert engine.semantic and engine.sigmoid_scores and engine.search_floor == 0.075
    assert engine.logit_scale == 112.0 and engine.concept_matrix.shape == (len(ai.FLAT_CONCEPTS), 2)


def test_the_log_says_the_packages_are_missing_not_the_model(downloaded, monkeypatch, caplog):
    monkeypatch.setattr(cp, "ready", lambda: False)
    assert ai.build_engine(downloaded).name == ai.LightEngine.name
    assert "torch, open_clip" in caplog.text and "vectors are kept" in caplog.text
    assert "not downloaded" not in caplog.text


def test_the_log_gives_core_mls_own_reason(downloaded, monkeypatch, caplog):
    monkeypatch.setattr(cp, "ready", lambda: True)
    monkeypatch.setattr(siglip, "SigLip", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no room")))
    assert ai.build_engine(downloaded).name == ai.LightEngine.name
    assert caplog.text.count("no room") == 2 and "No module named" not in caplog.text


# -- the real model, where it is ------------------------------------------------------

@pytest.mark.real_models
def test_the_real_model_gives_pytorchs_vectors(core_ml):  # noqa: F811
    folder = model_catalog.models_root() / "siglip2"
    if not model_catalog.installed("siglip2") or model_catalog.packages_not_here("siglip2"):
        pytest.skip("SigLIP 2 and PyTorch are not both here")
    theirs = ai.ClipEngine("ViT-B-16-SigLIP2", str(folder / siglip.WEIGHTS), None, str(folder),
                           ai.SIGLIP2_LABEL)
    ours = ai.CoreMLClipEngine(folder)
    assert ours.model_id == theirs.model_id
    assert ours.logit_scale == pytest.approx(theirs.logit_scale)
    texts = ["the beach at sunset", "Amma\u2019s birthday cake", "\u0b85\u0bae\u0bcd\u0bae\u0bbe", "",
             "word " * 90, "\ufb01reworks \uff12\uff10\uff11\uff19", "\U0001f468\u200d\U0001f469\u200d\U0001f467 at home"]
    assert (ours._siglip.words(texts) == theirs.tokenizer(texts).numpy()).all()
    assert (ours.embed_texts(texts) * theirs.embed_texts(texts)).sum(1).min() > 0.9999
    paths = [DATA / "portrait.jpg", DATA / "face.jpg"]
    images = [Image.open(path) for path in paths]
    assert (ours.embed_images(images) * theirs.embed_images(images)).sum(1).min() > 0.9999
    for mine, his in zip(ours.analyse(paths, tag_threshold=0.085), theirs.analyse(paths, tag_threshold=0.085)):
        assert mine["tags"] == his["tags"] and mine["nsfw_score"] == pytest.approx(his["nsfw_score"], abs=1e-4)
