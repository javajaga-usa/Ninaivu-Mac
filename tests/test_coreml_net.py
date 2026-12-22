"""ONNX networks written again for Core ML (`runtime/coreml_net.py`).

Two things matter and are checked here: the numbers that come out are the
ones the ONNX model would have given, worked out by hand in NumPy from small
made-up networks, and anything the converter does not know is refused, since
a network that is slightly wrong only answers badly.
"""

from __future__ import annotations

import shutil
import struct
import sys

import numpy as np
import pytest

from ninaivu.models.faces import arcface, engine as faces_mod
from ninaivu.runtime import apple, coreml_net as net
from ninaivu.runtime.coreml_net import _float, _int, _part


# -- a small ONNX file, written by hand ----------------------------------------

def tensor(name, values):
    values = np.asarray(values)
    whole = values.dtype.kind == "i"
    raw = values.astype("<i8" if whole else "<f4").tobytes()
    return (b"".join(_int(1, n) for n in values.shape) + _int(2, 7 if whole else 1)
            + _part(8, name) + _part(9, raw))


def node(op, inputs, output, **settings):
    out = b"".join(_part(1, name) for name in inputs) + _part(2, output) + _part(4, op)
    for name, value in settings.items():
        body = _part(1, name)
        if isinstance(value, float):
            body += _float(2, value)
        elif isinstance(value, int):
            body += _int(3, value)
        elif isinstance(value, str):
            body += _part(4, value)
        else:
            body += b"".join(_int(8, n) for n in value)
        out += _part(5, body)
    return out


def model(path, nodes, weights, *outputs):
    graph = (b"".join(_part(1, n) for n in nodes)
             + b"".join(_part(5, tensor(name, value)) for name, value in weights.items())
             + _part(11, _part(1, "picture"))
             + b"".join(_part(12, _part(1, name)) for name in outputs))
    path.write_bytes(_int(1, 8) + _part(7, graph))
    return path


NUMBERS = np.random.default_rng(5)


def some(*shape):
    return NUMBERS.normal(size=shape).astype("float32")


def recogniser(path):
    """ArcFace's shape in miniature: a convolution, its normalisation, a
    slope per channel, then a product whose normalisation is folded into it."""
    w = {"k": some(4, 3, 3, 3), "kb": some(4),
         "g": some(4), "b": some(4), "m": some(4), "v": abs(some(4)) + 0.5,
         "slope": some(4, 1, 1), "full": some(5, 4 * 4 * 4), "fb": some(5),
         "g2": some(5), "b2": some(5), "m2": some(5), "v2": abs(some(5)) + 0.5}
    model(path, [
        node("Conv", ["picture", "k", "kb"], "a", kernel_shape=[3, 3], strides=[2, 2],
             pads=[1, 1, 1, 1]),
        node("BatchNormalization", ["a", "g", "b", "m", "v"], "n", epsilon=1e-3),
        node("PRelu", ["n", "slope"], "p"),
        node("Flatten", ["p"], "f", axis=1),
        node("Gemm", ["f", "full", "fb"], "d", transB=1),
        node("BatchNormalization", ["d", "g2", "b2", "m2", "v2"], "out", epsilon=1e-3),
    ], w, "out")
    return w


def by_hand(w, picture):
    padded = np.pad(picture, ((0, 0), (1, 1), (1, 1)))
    a = np.array([[[np.sum(padded[:, y:y + 3, x:x + 3] * k) + kb
                    for x in range(0, 8, 2)] for y in range(0, 8, 2)]
                  for k, kb in zip(w["k"], w["kb"])])
    n = ((a - w["m"][:, None, None]) * w["g"][:, None, None]
         / np.sqrt(w["v"] + 1e-3)[:, None, None] + w["b"][:, None, None])
    p = np.where(n > 0, n, n * w["slope"])
    d = w["full"] @ p.reshape(-1) + w["fb"]
    return (d - w["m2"]) * w["g2"] / np.sqrt(w["v2"] + 1e-3) + w["b2"]


# -- the conversion, with no Mac needed -----------------------------------------

def test_the_last_normalisation_goes_into_the_product(tmp_path):
    recogniser(tmp_path / "r.onnx")
    made, answers = net.convert(tmp_path / "r.onnx", (3, 8, 8))
    assert answers == [{"name": "out", "layer": "out", "row": 0}]
    network = next(value for field, value in net._fields(memoryview(made)) if field == 500)
    layers = [value for field, value in net._fields(network) if field == 1]
    assert len(layers) == 5, "six layers, one of them folded away"


@pytest.mark.parametrize("nodes, why", [
    ([node("Softmax", ["picture"], "out")], "Softmax"),
    ([node("Conv", ["picture", "k"], "out", kernel_shape=[3, 3], dilations=[2, 2])], "dilated"),
    ([node("Conv", ["picture", "k"], "out", kernel_shape=[3, 3], auto_pad="SAME_UPPER")], "auto_pad"),
    ([node("MaxPool", ["picture"], "out", kernel_shape=[3, 3], strides=[2, 2])], "evenly"),
    ([node("Mul", ["picture", "three"], "out")], "more than one number"),
    ([node("Resize", ["picture"], "out", mode="linear")], "doubling"),
    ([node("Transpose", ["picture"], "out", perm=[0, 2, 1, 3])], "transposition"),
])
def test_what_is_not_known_is_refused(tmp_path, nodes, why):
    path = model(tmp_path / "m.onnx", nodes, {"k": some(4, 3, 3, 3), "three": some(3)}, "out")
    with pytest.raises(net.Unsupported, match=why):
        net.convert(path, (3, 8, 8))


def test_a_file_cut_short_or_of_another_kind_is_refused(tmp_path):
    recogniser(tmp_path / "r.onnx")
    whole = (tmp_path / "r.onnx").read_bytes()
    (tmp_path / "cut.onnx").write_bytes(whole[:len(whole) // 2])
    (tmp_path / "text.onnx").write_bytes(struct.pack("<I", 15))
    for name in ("cut.onnx", "text.onnx"):
        with pytest.raises(net.Unsupported):
            net.convert(tmp_path / name, (3, 8, 8))


# -- the numbers, on a Mac that can run it ---------------------------------------

@pytest.fixture()
def core_ml(monkeypatch):
    if sys.platform != "darwin" or shutil.which("swiftc") is None:
        pytest.skip("Core ML needs a Mac with the Swift compiler")
    monkeypatch.setenv(apple.SWITCH, "1")
    monkeypatch.setenv("NINAIVU_APPLE_CACHE", str(apple._cache_dir()))  # the helper, built once
    apple.reset()
    if not net.ready():
        pytest.skip("the helper could not be built here")
    yield
    apple.reset()


def test_the_answers_are_the_onnx_models_own(tmp_path, core_ml, monkeypatch):
    monkeypatch.setattr(net, "_folder", lambda: tmp_path / "cache")
    w = recogniser(tmp_path / "r.onnx")
    picture = NUMBERS.integers(0, 256, size=(3, 8, 8), dtype="uint8")
    want = by_hand(w, picture.astype("float32") / 127.5 - 1)
    for units, close in (("cpu", 1e-3), ("all", 2e-2)):
        (got,) = net.Net(tmp_path / "r.onnx", (3, 8, 8), units=units).run(
            picture, scale=1 / 127.5, bias=-1)
        assert np.allclose(got.reshape(-1), want, atol=close * np.abs(want).max()), units


def test_a_map_given_as_rows_comes_back_as_rows(tmp_path, core_ml, monkeypatch):
    """SCRFD's outputs: channels last, a row for each anchor."""
    monkeypatch.setattr(net, "_folder", lambda: tmp_path / "cache")
    kernel = some(4, 3, 1, 1)
    path = model(tmp_path / "s.onnx", [
        node("Conv", ["picture", "k"], "c", kernel_shape=[1, 1]),
        node("Transpose", ["c"], "t", perm=[2, 3, 0, 1]),
        node("Reshape", ["t", "to"], "out"),
    ], {"k": kernel, "to": np.array([-1, 2])}, "out")
    picture = NUMBERS.integers(0, 256, size=(3, 6, 4), dtype="uint8")
    want = np.einsum("oi,ihw->hwo", kernel[:, :, 0, 0], picture.astype("float32")).reshape(-1, 2)
    (got,) = net.Net(path, (3, 6, 4), units="cpu").run(picture, scale=1.0, bias=0.0)
    assert got.shape == want.shape == (48, 2)
    assert np.allclose(got, want, rtol=1e-3, atol=0.1)


def test_a_model_is_made_once_and_again_when_its_file_changes(tmp_path, core_ml, monkeypatch):
    monkeypatch.setattr(net, "_folder", lambda: tmp_path / "cache")
    made = []
    convert = net.convert
    monkeypatch.setattr(net, "convert", lambda *a: made.append(a) or convert(*a))
    recogniser(tmp_path / "r.onnx")
    for _ in range(2):
        net.Net(tmp_path / "r.onnx", (3, 8, 8))
    assert len(made) == 1
    recogniser(tmp_path / "r.onnx")
    net.Net(tmp_path / "r.onnx", (3, 8, 8))
    assert len(made) == 2


# -- the face models use it --------------------------------------------------------

def test_arcface_is_offered_wherever_core_ml_runs(tmp_path, monkeypatch):
    """ONNX Runtime has no build for this Python: needing it meant the choice
    of ArcFace quietly did nothing."""
    monkeypatch.setattr(apple, "wanted", lambda: False)
    folder = tmp_path / "models" / "buffalo_l"
    folder.mkdir(parents=True)
    for name in (arcface.DETECTOR_FILE, arcface.RECOGNIZER_FILE):
        (folder / name).write_bytes(b"x")
    monkeypatch.setattr(faces_mod, "models_dir", lambda state: tmp_path / "models")
    monkeypatch.setattr(arcface, "Recogniser", lambda folder, device=None: object())
    monkeypatch.setattr(arcface, "runnable", lambda: True)
    assert faces_mod.FaceEngine(tmp_path, model="arcface").available
    monkeypatch.setattr(arcface, "runnable", lambda: False)
    engine = faces_mod.FaceEngine(tmp_path, model="arcface")
    assert not engine.available and "Core ML" in str(engine.unavailable_reason)
