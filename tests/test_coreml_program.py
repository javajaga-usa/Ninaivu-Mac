"""The larger ONNX models written as Core ML programs (`runtime/coreml_program.py`).

As for the smaller ones (test_coreml_net.py): the numbers that come out are
checked against the same arithmetic done by hand in NumPy, and what is not
known is refused. The four real models were compared with ONNX Runtime itself
when this was written; it has no build for this Python, so not here.
"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import os

import numpy as np
import pytest
from PIL import Image

from ninaivu.media import model_catalog, onnx_tools
from ninaivu.models.colour import runner
from ninaivu.runtime import apple, coreml_program as cp
from test_coreml_net import core_ml, model, node, some  # noqa: F401 - core_ml is a fixture


def whole(*values):
    return np.array(values, dtype="int64")


def answer(tmp_path, monkeypatch, nodes, weights, picture, units="gpu"):
    monkeypatch.setattr(cp, "_folder", lambda: tmp_path / "cache")
    path = model(tmp_path / "m.onnx", nodes, weights, "out")
    return cp.Program(path, {"picture": picture.shape}, units=units).run({"picture": picture})[0]


def windows(x, weight, stride=1, pad=0):
    """A convolution by hand: every output channel sees every input one."""
    x = np.pad(x, ((0, 0), (0, 0), (pad, pad), (pad, pad)))
    seen = np.lib.stride_tricks.sliding_window_view(x, weight.shape[2:], (2, 3))[:, :, ::stride, ::stride]
    return np.einsum("nchwij,ocij->nohw", seen, weight)


# -- the conversion, with no Mac needed ---------------------------------------------

@pytest.mark.parametrize("nodes, why", [
    ([node("Tanh", ["picture"], "out")], "Tanh"),
    ([node("Conv", ["picture", "k"], "out", kernel_shape=[3, 3], dilations=[2, 2])], "dilations"),
    ([node("Conv", ["picture", "k"], "out", kernel_shape=[3, 3], auto_pad="SAME_UPPER")], "auto_pad"),
    ([node("Resize", ["picture", "", "up"], "out", mode="cubic")], "resizing of another"),
    ([node("Resize", ["picture", "", "up"], "out", mode="nearest",
           coordinate_transformation_mode="align_corners")], "align_corners"),
    ([node("Pad", ["picture", "pads"], "out")], "edge"),
    ([node("DepthToSpace", ["picture"], "out", blocksize=1)], "another order"),
    ([node("Pow", ["picture", "three"], "out")], "square"),
    ([node("Einsum", ["picture", "k"], "out", equation="abcd,efgh->ab")], "product"),
    ([node("Reshape", ["picture", "seven"], "out")], "add up"),
    ([node("Shape", ["picture"], "out")], "depend on the picture"),
])
def test_what_is_not_known_is_refused(tmp_path, nodes, why):
    path = model(tmp_path / "m.onnx", nodes, {
        "k": some(4, 3, 3, 3), "up": np.array([1, 1, 2, 2], "float32"), "seven": whole(7, -1),
        "pads": whole(0, 0, 1, 1, 0, 0, 1, 1), "three": np.array(3, "float32")}, "out")
    with pytest.raises(cp.Unsupported, match=why):
        cp.convert(path, {"picture": (1, 3, 8, 8)}, tmp_path / "p")


def test_sizes_and_tables_are_worked_out_beforehand(tmp_path):
    """Half of these files only works out sizes; none of it reaches the Mac."""
    path = model(tmp_path / "m.onnx", [
        node("Shape", ["picture"], "s"), node("Gather", ["s", "two"], "h", axis=0),
        node("Unsqueeze", ["h", "nought"], "hs"), node("Concat", ["hs", "rest"], "to", axis=0),
        node("Reshape", ["picture", "to"], "out"),
    ], {"two": np.array(2), "nought": whole(0), "rest": whole(-1)}, "out")
    cp.convert(path, {"picture": (1, 3, 8, 6)}, tmp_path / "p")
    made = (tmp_path / "p/Data/com.apple.CoreML/model.mlmodel").read_bytes()
    assert b"reshape" in made and b"gather" not in made and b"concat" not in made


def test_deleting_a_model_removes_what_was_made_of_it_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "_folder", lambda: tmp_path / "cache")
    ours, theirs = tmp_path / "a" / "m.onnx", tmp_path / "b" / "m.onnx"
    for at, source in enumerate((ours, theirs)):
        folder = tmp_path / "cache" / f"m-{at}"
        folder.mkdir(parents=True)
        (folder / "answers.json").write_text(json.dumps({"source": str(source)}))
    (tmp_path / "cache" / "m-net").mkdir()
    (tmp_path / "cache" / "m-net" / "answers.json").write_text("[]")      # coreml_net's own notes
    cp.forget(ours)
    assert sorted(p.name for p in (tmp_path / "cache").iterdir()) == ["m-1", "m-net"]


# -- the numbers, on a Mac that can run it --------------------------------------------

def test_a_weight_made_from_the_picture_and_the_resizings(tmp_path, core_ml, monkeypatch):  # noqa: F811
    """GFPGAN's: a convolution whose weight is scaled by the picture, and the
    picture made half and twice the size."""
    x, k = some(1, 3, 8, 8), some(4, 3, 3, 3)
    got = answer(tmp_path, monkeypatch, [
        node("Resize", ["picture", "", "half"], "small", mode="linear",
             coordinate_transformation_mode="half_pixel"),
        node("ReduceMean", ["small"], "mean", axes=[1, 2, 3], keepdims=1),
        node("Mul", ["mean", "k"], "w"),
        node("Conv", ["small", "w"], "c", pads=[1, 1, 1, 1], kernel_shape=[3, 3]),
        node("LeakyRelu", ["c"], "l", alpha=0.2),
        node("Resize", ["l", "", "twice"], "big", mode="linear",
             coordinate_transformation_mode="half_pixel"),
        node("Resize", ["big", "", "twice"], "out", mode="nearest"),
    ], {"k": k, "half": np.array([1, 1, .5, .5], "float32"),
        "twice": np.array([1, 1, 2, 2], "float32")}, x)
    small = x.reshape(1, 3, 4, 2, 4, 2).mean((3, 5))
    c = windows(small, small.mean() * k, pad=1)
    c = np.where(c > 0, c, 0.2 * c)
    at = np.clip((np.arange(8) + 0.5) / 2 - 0.5, 0, 3)
    low = np.minimum(at.astype(int), 2)
    mix = np.zeros((8, 4))
    mix[np.arange(8), low], mix[np.arange(8), low + 1] = 1 - (at - low), at - low
    big = np.einsum("yh,xw,nchw->ncyx", mix, mix, c)
    assert np.allclose(got, big.repeat(2, 2).repeat(2, 3), atol=1e-4)


def test_edges_widening_and_slices_taken_backwards(tmp_path, core_ml, monkeypatch):  # noqa: F811
    """LaMa's: mirrored edges, a convolution run the other way, a table turned."""
    x, k, b = some(1, 3, 6, 6), some(3, 2, 3, 3), some(2)
    got = answer(tmp_path, monkeypatch, [
        node("Pad", ["picture", "pads"], "p", mode="reflect"),
        node("Slice", ["p", "from", "to", "axis", "back"], "turned"),
        node("ConvTranspose", ["turned", "k", "b"], "out", kernel_shape=[3, 3], strides=[2, 2],
             pads=[1, 1, 1, 1], output_padding=[1, 1]),
    ], {"pads": whole(0, 0, 1, 1, 0, 0, 1, 1), "from": whole(-2), "to": whole(0),
        "axis": whole(3), "back": whole(-1), "k": k, "b": b}, x)
    turned = np.pad(x, ((0, 0), (0, 0), (1, 1), (1, 1)), mode="reflect")[..., -2:0:-1]
    full = np.zeros((1, 2, 17, 13))
    for y in range(8):
        for z in range(6):
            full[0, :, 2 * y:2 * y + 3, 2 * z:2 * z + 3] += np.einsum("c,coij->oij", turned[0, :, y, z], k)
    assert np.allclose(got, full[:, :, 1:, 1:] + b[:, None, None], atol=1e-4)


def test_attention_and_channels_laid_out_as_a_picture(tmp_path, core_ml, monkeypatch):  # noqa: F811
    """DDColor's: softmax and erf, products of two things from the picture,
    a normalisation, and channels turned into pixels."""
    x = some(1, 4, 6, 6)
    got = answer(tmp_path, monkeypatch, [
        node("Reshape", ["picture", "rows"], "r"),
        node("Transpose", ["r"], "t", perm=[0, 2, 1]),
        node("MatMul", ["r", "t"], "m"),
        node("Div", ["m", "six"], "d"),
        node("Softmax", ["d"], "s", axis=-1),
        node("Einsum", ["s", "picture"], "e", equation="bqc,bchw->bqhw"),
        node("BatchNormalization", ["e", "g", "b", "mean", "v"], "n", epsilon=1e-3),
        node("Erf", ["n"], "f"),
        node("DepthToSpace", ["f"], "out", blocksize=2, mode="CRD"),
    ], w := {"rows": whole(0, 4, -1), "six": np.array(6, "float32"), "g": some(4), "b": some(4),
             "mean": some(4), "v": abs(some(4)) + 0.5}, x)
    r = x.reshape(4, 36).astype("float64")
    m = np.exp(r @ r.T / 6)
    e = np.einsum("qc,chw->qhw", m / m.sum(-1, keepdims=True), x[0])
    n = ((e - w["mean"][:, None, None]) / np.sqrt(w["v"] + 1e-3)[:, None, None]
         * w["g"][:, None, None] + w["b"][:, None, None])
    f = np.vectorize(math.erf)(n)
    want = f.reshape(1, 2, 2, 6, 6).transpose(0, 3, 1, 4, 2).reshape(1, 1, 12, 12)
    assert np.allclose(got, want, atol=1e-4)


def test_a_program_is_made_once_and_its_helper_ends(tmp_path, core_ml, monkeypatch):  # noqa: F811
    x, made, convert = some(1, 3, 4, 4), [], cp.convert
    monkeypatch.setattr(cp, "convert", lambda *a: made.append(a) or convert(*a))
    for _ in range(2):
        assert np.allclose(answer(tmp_path, monkeypatch, [node("Neg", ["picture"], "out")], {}, x), -x)
        os.utime(tmp_path / "m.onnx", ns=(1, 1))
        cp.Program(tmp_path / "m.onnx", {"picture": x.shape})
    assert len(made) == 3, "made anew for the rewritten file, and once for the one that stayed"
    helper = apple._programs["pictures"].helper
    assert helper is not None and helper.alive() and helper is not apple._helper
    apple.end_programs()
    assert not helper.alive() and apple._programs["pictures"].helper is None


# -- the tools use it -----------------------------------------------------------------

def test_the_four_tools_are_offered_without_onnx_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None)
    monkeypatch.setattr(cp, "ready", lambda: False)
    for model_id in model_catalog.ON_CORE_ML - {"siglip2"}:
        assert model_catalog.missing_packages(model_id) == ["onnxruntime"]
    assert model_catalog.missing_packages("siglip2") == ["torch", "open_clip", "transformers"]
    monkeypatch.setattr(cp, "ready", lambda: True)
    for model_id in model_catalog.ON_CORE_ML:
        assert model_catalog.missing_packages(model_id) == []
    monkeypatch.setitem(model_catalog.MODELS, "another", {"requires": ["onnxruntime"]})
    assert model_catalog.missing_packages("another") == ["onnxruntime"], "not one of the four"
    placed = tmp_path / "ddcolor.onnx"
    placed.write_bytes(b"x")
    monkeypatch.setattr(onnx_tools, "colorize_model_path", lambda: placed)
    monkeypatch.setattr(runner, "model_path", lambda: placed)
    assert onnx_tools.available("colorize") and runner.ready() is None


def test_a_small_tile_is_filled_out_and_cut_back(tmp_path, monkeypatch):
    """The program takes whole tiles only; a photograph's last ones are not."""
    asked = []

    class Fake:
        def __init__(self, path, shapes):
            self.model = tmp_path
            assert shapes == {"input": (1, 3, 256, 256)}

        def run(self, feeds):
            asked.append(feeds["input"])
            return [feeds["input"].repeat(4, 2).repeat(4, 3)]

    monkeypatch.setattr(cp, "ready", lambda: True)
    monkeypatch.setattr(cp, "Program", Fake)
    monkeypatch.setattr(onnx_tools, "available", lambda model_id: True)
    monkeypatch.setattr(onnx_tools, "_sessions", {})
    photo = Image.effect_noise((300, 70), 60).convert("RGB")
    out = io.BytesIO()
    photo.save(out, "PNG")
    made = np.asarray(Image.open(io.BytesIO(onnx_tools.upscale(out.getvalue()))))
    assert np.array_equal(made, np.asarray(photo).repeat(4, 0).repeat(4, 1))
    assert (asked[-1][:, :, 70:] == asked[-1][:, :, 69:70]).all(), "its edge, repeated"
