"""The larger ONNX models, written as Core ML programs and run on the graphics chip.

:mod:`ninaivu.runtime.coreml_net` turns ArcFace's plain networks into Core
ML's older, layer-by-layer format. Colourising (DDColor), object removal
(LaMa), face restoring (GFPGAN) and upscaling (Real-ESRGAN) need more than
that format says well: attention, weights worked out while the network runs, a
Fourier transform made of matrix products. Core ML's newer format is a
*program*, a list of operations much like ONNX's own, so each ONNX layer
becomes the operation, or the two or three, that do the same arithmetic.

A good half of these files is not arithmetic on the picture at all: it works
out sizes, or tables that come out the same every time. The picture's size is
fixed here, so all of that is done once, now, in NumPy, and only what depends
on the picture is written into the program.

Everything is kept in 32-bit floats, which is why these run on the graphics
chip and not the Neural Engine: that one works in 16 bits, and the point is to
give the ONNX model's own answer. As in :mod:`coreml_net` nothing is guessed:
a layer, or a setting of one, not known here raises :class:`Unsupported`.

The program and its weights are made and compiled once per Mac, into the
user's caches folder. The downloaded ONNX file stays as it is.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import shutil
import struct
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator, Mapping, Sequence

import numpy as np

from .coreml_net import (Unsupported, _described, _folder, _int, _Node, _packed, _part, _read,
                         ready)

log = logging.getLogger(__name__)

__all__ = ["Program", "Unsupported", "convert", "ready"]

#: Part of the compiled program's name, so a change to the conversion below
#: makes it again rather than running yesterday's.
CONVERTER = 1

SPECIFICATION, OPSET = 6, "CoreML5"
BOOL, STRING, FLOAT, WHOLE = 1, 2, 11, 23       # MIL's DataType
#: A constant of up to this many values is written in the program itself.
SMALL = 16

Shape = tuple[int, ...]


# ---------------------------------------------------------------------------
# What does not depend on the picture, worked out now
# ---------------------------------------------------------------------------

def _divided(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if a.dtype.kind == "f":
        return a / b
    if np.any(a < 0) or np.any(b <= 0):
        raise Unsupported("a division of negative whole numbers")
    return a // b


def _cast(node: _Node, value: np.ndarray) -> np.ndarray:
    kinds = {1: "float32", 10: "float32", 6: "int64", 7: "int64", 9: "bool"}
    to = kinds.get(node.settings.get("to"))                    # type: ignore[arg-type]
    if to is None:
        raise Unsupported(f"values cast to kind {node.settings.get('to')}")
    return value.astype(to)


def _slices(rank: int, starts: Any, ends: Any, axes: Any = None, steps: Any = None) -> tuple:
    out = [slice(None)] * rank
    starts, ends = [int(n) for n in starts], [int(n) for n in ends]
    axes = range(len(starts)) if axes is None else [int(n) for n in axes]
    steps = [1] * len(starts) if steps is None else [int(n) for n in steps]
    for start, end, axis, step in zip(starts, ends, axes, steps):
        # With a step back, an end before the start of the row means "to the
        # very first value", which Python writes as no end at all.
        out[axis] = slice(start, None if step < 0 and end < -(1 << 31) else end, step)
    return tuple(out)


def _told_shape(shape: Sequence[int], value: Any) -> Shape:
    """ONNX's Reshape target: 0 keeps a size, -1 is what is left over."""
    to = [int(n) for n in np.asarray(value).reshape(-1)]
    to = [shape[at] if size == 0 else size for at, size in enumerate(to)]
    whole = int(np.prod(shape, dtype="int64"))
    if to.count(-1) == 1:
        rest = int(np.prod([n for n in to if n != -1], dtype="int64"))
        to[to.index(-1)] = whole // max(rest, 1)
    if any(n < 0 for n in to) or int(np.prod(to, dtype="int64")) != whole:
        raise Unsupported("a reshaping that does not add up")
    return tuple(to)


def _axes(node: _Node, given: Sequence[np.ndarray | None]) -> list[int] | None:
    """An operation's axes, a setting in older files and an input in newer."""
    if len(given) > 1 and given[1] is not None:
        return [int(n) for n in given[1].reshape(-1)]
    return node.settings.get("axes")


def _wider(shape: Shape, axes: Sequence[int]) -> Shape:
    rank = len(shape) + len(axes)
    where, left = {axis % rank for axis in axes}, iter(shape)
    return tuple(1 if at in where else next(left) for at in range(rank))


def _narrower(shape: Shape, axes: Sequence[int] | None) -> Shape:
    if axes is None:
        return tuple(n for n in shape if n != 1)
    where = {axis % len(shape) for axis in axes}
    if any(shape[at] != 1 for at in where):
        raise Unsupported("a squeeze of more than one value")
    return tuple(n for at, n in enumerate(shape) if at not in where)


def _known(node: _Node, given: list[Any]) -> np.ndarray:
    """*node*'s answer when everything it is given is known beforehand."""
    op, settings = node.op, node.settings
    simple: dict[str, Callable[..., np.ndarray]] = {
        "Add": np.add, "Sub": np.subtract, "Mul": np.multiply, "Div": _divided,
        "Sqrt": np.sqrt, "Sin": np.sin, "Cos": np.cos, "Neg": np.negative,
        "Not": np.logical_not, "MatMul": np.matmul, "Identity": lambda a: a,
        "Pow": lambda a, b: np.power(a, b).astype(a.dtype)}
    if op in simple:
        return np.asarray(simple[op](*given))
    first: Any = given[0] if given else None
    if op == "Constant":
        if set(settings) != {"value"}:
            raise Unsupported("a constant that is not a table")
        return settings["value"]
    if op == "Cast":
        return _cast(node, first)
    if op == "Concat":
        return np.concatenate(given, axis=settings["axis"])
    if op == "Gather":
        return np.take(first, given[1], axis=settings.get("axis") or 0)
    if op == "Slice":
        return first[_slices(first.ndim, *given[1:])]
    if op == "Reshape":
        return first.reshape(_told_shape(first.shape, given[1]))
    if op == "Transpose":
        return first.transpose(settings.get("perm"))
    if op == "Unsqueeze":
        return first.reshape(_wider(first.shape, _axes(node, given) or []))
    if op == "Squeeze":
        return first.reshape(_narrower(first.shape, _axes(node, given)))
    if op == "ConstantOfShape":
        fill = settings.get("value", np.zeros(1, "float32"))
        return np.full([int(n) for n in first], fill[0], dtype=fill.dtype)
    if op == "Expand":
        return first * np.ones([int(n) for n in given[1]], first.dtype)
    if op == "Tile":
        return np.tile(first, [int(n) for n in given[1]])
    if op == "Range":
        return np.arange(*(n.reshape(-1)[0] for n in given), dtype=first.dtype)
    if op == "CumSum":
        if settings.get("exclusive") or settings.get("reverse"):
            raise Unsupported("a running sum of another kind")
        return np.cumsum(first, axis=int(given[1].reshape(-1)[0]), dtype=first.dtype)
    if op == "Einsum":
        return np.einsum(settings["equation"], *given)
    raise Unsupported(f"the layer {op} on a table")


# ---------------------------------------------------------------------------
# Writing the program
# ---------------------------------------------------------------------------

def _type(kind: int, shape: Sequence[int]) -> bytes:
    """A MIL ValueType: a tensor of *kind* and *shape*."""
    sizes = b"".join(_part(3, _part(1, _int(1, n))) for n in shape)
    return _part(1, _int(1, kind) + _int(2, len(shape)) + sizes)


def _entry(field: int, key: str, value: bytes) -> bytes:
    return _part(field, _part(1, key) + _part(2, value))


def _value(value: Any) -> bytes:
    """A MIL Value holding *value* itself: a text, a yes or no, a number, or
    a small array of whole numbers or floats."""
    if isinstance(value, str):
        kind, shape, held = STRING, (), _part(4, _part(1, value))
    else:
        array = np.asarray(value)
        shape = array.shape
        flat = array.reshape(-1)
        if array.dtype.kind == "b":
            kind, held = BOOL, _part(3, _packed(1, flat.astype(int).tolist()))
        elif array.dtype.kind == "i":
            kind, held = WHOLE, _part(2, _packed(1, flat.tolist()))
        else:
            kind, held = FLOAT, _part(1, _part(1, flat.astype("<f4").tobytes()))
    return _part(2, _type(kind, shape)) + _part(3, _part(1, held))


class _Weights:
    """Core ML's weights file: a header, then each table after a note of its
    own saying what it is and where it starts, everything on 64-byte lines."""

    def __init__(self, file: BinaryIO) -> None:
        self.file, self.count = file, 0
        file.write(bytes(64))

    def add(self, values: np.ndarray) -> int:
        data = np.ascontiguousarray(values, dtype="<f4")
        note = self.file.tell()
        self.file.write(struct.pack("<IIQQ", 0xDEADBEEF, 2, data.nbytes, note + 64).ljust(64, b"\0"))
        self.file.write(data.data if data.size else b"")
        self.file.write(bytes(-data.nbytes % 64))
        self.count += 1
        return note

    def finish(self) -> None:
        self.file.seek(0)
        self.file.write(struct.pack("<II", self.count, 2))


class _Writer:
    """The operations written so far, what is known beforehand, and the shape
    of everything that is not."""

    def __init__(self, nodes: list[_Node], weights: dict[str, np.ndarray],
                 shapes: Mapping[str, Shape], store: _Weights) -> None:
        self.nodes, self.store = nodes, store
        self.known: dict[str, np.ndarray] = dict(weights)
        self.shapes: dict[str, Shape] = dict(shapes)
        #: What each ONNX result is called in the program, whose names may
        #: hold only letters, figures and underscores.
        self.names: dict[str, str] = {name: f"in{at}" for at, name in enumerate(shapes)}
        self.lines: list[bytes] = []
        self.tables: dict[str, str] = {}

    # -- one line of the program ------------------------------------------

    def _const(self, value: Any, table: np.ndarray | None = None) -> str:
        name = f"c{len(self.lines)}"
        if table is None:
            held = _value(value)
            array = np.asarray(0 if isinstance(value, str) else value)
            kind = (STRING if isinstance(value, str) else
                    {"b": BOOL, "i": WHOLE, "f": FLOAT}[array.dtype.kind])
            shape: Shape = array.shape
        else:
            kind, shape = FLOAT, table.shape
            held = _part(2, _type(kind, shape)) + _part(
                5, _part(1, "@model_path/weights/weight.bin") + _int(2, self.store.add(table)))
        self.lines.append(
            _part(1, "const") + _part(3, _part(1, name) + _part(2, _type(kind, shape)))
            + _entry(5, "name", _value(name)) + _entry(5, "val", held))
        return name

    def table(self, value: Any) -> str:
        """Floats known beforehand, as something the program can name."""
        value = np.asarray(value)
        if value.dtype.kind != "f":
            raise Unsupported("whole numbers where the picture's values are used")
        return self._const(value) if value.size <= SMALL else self._const(None, table=value)

    def called(self, name: str) -> str:
        """The program's name for an ONNX value, known beforehand or not."""
        if name in self.names:
            return self.names[name]
        if name not in self.known:
            raise Unsupported(f"a value nothing makes: {name}")
        if name not in self.tables:
            self.tables[name] = self.table(self.known[name])
        return self.tables[name]

    def line(self, op: str, size: Shape, /, **given: Any) -> str:
        """One operation. A ``str`` is a name in the program, a list of them
        several; anything else is written as a constant (a text to be given
        as such is wrapped in a one-item tuple)."""
        parts = b""
        for key, value in given.items():
            if isinstance(value, tuple) and len(value) == 1 and isinstance(value[0], str):
                names = [self._const(value[0])]
            elif isinstance(value, str):
                names = [value]
            elif isinstance(value, list) and value and isinstance(value[0], str):
                names = value
            else:
                names = [self._const(np.asarray(value, dtype="int32")
                                     if isinstance(value, (list, tuple)) else value)]
            parts += _entry(2, key, b"".join(_part(1, _part(1, name)) for name in names))
        name = f"v{len(self.lines)}"
        self.lines.append(_part(1, op) + parts
                          + _part(3, _part(1, name) + _part(2, _type(FLOAT, size)))
                          + _entry(5, "name", _value(name)))
        if len(size) > 5:
            raise Unsupported("a table of more than five dimensions")
        return name

    def made(self, node: _Node, op: str, size: Shape, /, **given: Any) -> None:
        self.keep(node, self.line(op, size, **given), size)

    def keep(self, node: _Node, name: str, shape: Shape, at: int = 0) -> None:
        self.names[node.outputs[at]], self.shapes[node.outputs[at]] = name, tuple(shape)

    def shape(self, name: str) -> Shape:
        return self.shapes[name] if name in self.shapes else self.known[name].shape

    def told(self, node: _Node, at: int) -> np.ndarray | None:
        """An input that must be known beforehand: a size, axes, a scale."""
        if len(node.inputs) <= at or not node.inputs[at]:
            return None
        if node.inputs[at] not in self.known:
            raise Unsupported(f"{node.op} told by the picture itself")
        return self.known[node.inputs[at]]

    @staticmethod
    def only(node: _Node, **fine: Any) -> None:
        """Refuse any setting that is not among *fine*. Each names the one
        value allowed, or ``...`` where the caller reads it."""
        for name, value in node.settings.items():
            if name not in fine or (fine[name] is not ... and value != fine[name]):
                raise Unsupported(f"{node.op} with {name} {value}")

    # -- the whole of it ----------------------------------------------------

    def write(self) -> None:
        for node in self.nodes:
            if node.op == "Shape":
                self.only(node)
                self.known[node.outputs[0]] = np.asarray(self.shape(node.inputs[0]), "int64")
            elif all(name in self.known or not name for name in node.inputs):
                if len(node.outputs) != 1:
                    raise Unsupported(f"the layer {node.op} on a table")
                self.known[node.outputs[0]] = _known(
                    node, [self.known[name] if name else None for name in node.inputs])
            else:
                how = getattr(self, f"_{node.op.lower()}", None)
                if how is None:
                    raise Unsupported(f"the layer {node.op}")
                how(node)

    # -- arithmetic -----------------------------------------------------------

    def _two(self, node: _Node, op: str) -> None:
        self.only(node)
        a, b = node.inputs
        self.made(node, op, np.broadcast_shapes(self.shape(a), self.shape(b)),
                  x=self.called(a), y=self.called(b))

    def _add(self, node: _Node) -> None:
        self._two(node, "add")

    def _sub(self, node: _Node) -> None:
        self._two(node, "sub")

    def _mul(self, node: _Node) -> None:
        self._two(node, "mul")

    def _div(self, node: _Node) -> None:
        self._two(node, "real_div")

    def _pow(self, node: _Node) -> None:
        power = self.told(node, 1)
        if power is None or power.size != 1 or float(power.reshape(-1)[0]) != 2.0:
            raise Unsupported("a power other than the square")
        name = self.called(node.inputs[0])
        self.made(node, "mul", self.shape(node.inputs[0]), x=name, y=name)

    def _one(self, node: _Node, op: str, **more: Any) -> None:
        self.made(node, op, self.shape(node.inputs[0]), x=self.called(node.inputs[0]), **more)

    def _sqrt(self, node: _Node) -> None:
        self._one(node, "sqrt")

    def _erf(self, node: _Node) -> None:
        self._one(node, "erf")

    def _relu(self, node: _Node) -> None:
        self._one(node, "relu")

    def _sigmoid(self, node: _Node) -> None:
        self._one(node, "sigmoid")

    def _neg(self, node: _Node) -> None:
        self._one(node, "mul", y=np.float32(-1))

    def _leakyrelu(self, node: _Node) -> None:
        self.only(node, alpha=...)
        self._one(node, "leaky_relu", alpha=np.float32(node.settings.get("alpha", 0.01)))

    def _softmax(self, node: _Node) -> None:
        self.only(node, axis=...)
        self._one(node, "softmax", axis=np.int32(node.settings.get("axis", -1)))

    def _clip(self, node: _Node) -> None:
        self.only(node)
        low, high = self.told(node, 1), self.told(node, 2)
        if low is None or high is None:
            raise Unsupported("a clip open at one end")
        self._one(node, "clip", alpha=np.float32(low.reshape(-1)[0]),
                  beta=np.float32(high.reshape(-1)[0]))

    def _identity(self, node: _Node) -> None:
        self.keep(node, self.called(node.inputs[0]), self.shape(node.inputs[0]))

    def _cast(self, node: _Node) -> None:
        # Between 16 and 32 bits: everything is 32 here.
        if node.settings.get("to") not in (1, 10):
            raise Unsupported("the picture's values as whole numbers")
        self._identity(node)

    def _batchnormalization(self, node: _Node) -> None:
        self.only(node, epsilon=..., momentum=..., training_mode=0)
        if len(self.shape(node.inputs[0])) != 4 or len(node.outputs) != 1:
            raise Unsupported("a normalisation of another kind")
        gamma, beta, mean, variance = (self.called(name) for name in node.inputs[1:5])
        self._one(node, "batch_norm", gamma=gamma, beta=beta, mean=mean, variance=variance,
                  epsilon=np.float32(node.settings.get("epsilon", 1e-5)))

    def _reduce(self, node: _Node, op: str) -> None:
        self.only(node, axes=..., keepdims=...)
        shape, axes = self.shape(node.inputs[0]), _axes(node, [None, self.told(node, 1)])
        if not axes:
            raise Unsupported(f"{node.op} over everything")
        keep = bool(node.settings.get("keepdims", 1))
        where = {axis % len(shape) for axis in axes}
        self.made(node, op, tuple(1 if at in where else n for at, n in enumerate(shape)
                                  if keep or at not in where),
                  x=self.called(node.inputs[0]), axes=sorted(where), keep_dims=np.bool_(keep))

    def _reducemean(self, node: _Node) -> None:
        self._reduce(node, "reduce_mean")

    def _reducesum(self, node: _Node) -> None:
        self._reduce(node, "reduce_sum")

    # -- products -------------------------------------------------------------

    def _product(self, x: str, y: str, shape: Shape) -> str:
        return self.line("matmul", shape, x=x, y=y, transpose_x=np.bool_(False),
                         transpose_y=np.bool_(False))

    def _matmul(self, node: _Node) -> None:
        self.only(node)
        a, b = (self.shape(name) for name in node.inputs)
        if min(len(a), len(b)) < 2 or a[-1] != b[-2]:
            raise Unsupported("a matrix product with a row of values")
        shape = (*np.broadcast_shapes(a[:-2], b[:-2]), a[-2], b[-1])
        self.keep(node, self._product(self.called(node.inputs[0]), self.called(node.inputs[1]),
                                      shape), shape)

    def _einsum(self, node: _Node) -> None:
        self.only(node, equation=...)
        equation = str(node.settings["equation"]).replace(" ", "")
        if equation == "ij,jk->ik":
            a, b = (self.shape(name) for name in node.inputs)
            shape: Shape = (a[0], b[1])
            self.keep(node, self._product(self.called(node.inputs[0]), self.called(node.inputs[1]),
                                          shape), shape)
        elif equation == "bqc,bchw->bqhw":
            x, y = (self.called(name) for name in node.inputs)
            (batch, rows, channels), (_, _, height, width) = (self.shape(n) for n in node.inputs)
            flat = (batch, channels, height * width)
            product = self._product(x, self.line("reshape", flat, x=y, shape=flat),
                                    (batch, rows, height * width))
            shape = (batch, rows, height, width)
            self.made(node, "reshape", shape, x=product, shape=shape)
        else:
            raise Unsupported(f"the product {equation}")

    def _gemm(self, node: _Node) -> None:
        self.only(node, alpha=1.0, beta=1.0, transA=0, transB=1)
        if node.settings.get("transB") != 1 or len(self.shape(node.inputs[0])) != 2:
            raise Unsupported("a matrix product of another kind")
        weight, bias = self.told(node, 1), self.told(node, 2)
        if weight is None or bias is None or bias.shape != weight.shape[:1]:
            raise Unsupported("a matrix product with no shift")
        self.made(node, "linear", (self.shape(node.inputs[0])[0], weight.shape[0]),
                  x=self.called(node.inputs[0]), weight=self.called(node.inputs[1]),
                  bias=self.called(node.inputs[2]))

    # -- windows ----------------------------------------------------------------

    def _windows(self, node: _Node, kernel: Sequence[int], **more: Any) -> tuple[Any, Any, Any]:
        self.only(node, kernel_shape=list(kernel), strides=..., pads=..., dilations=[1, 1],
                  auto_pad="NOTSET", **more)
        if len(self.shape(node.inputs[0])) != 4:
            raise Unsupported(f"{node.op} on something other than a map")
        return (self.shape(node.inputs[0]), node.settings.get("strides") or [1, 1],
                node.settings.get("pads") or [0, 0, 0, 0])

    def _bias(self, node: _Node) -> dict[str, str]:
        if len(node.inputs) < 3 or not node.inputs[2]:
            return {}
        self.told(node, 2)
        return {"bias": self.called(node.inputs[2])}

    def _conv(self, node: _Node) -> None:
        weight = self.shape(node.inputs[1])                    # may come from the picture
        shape, strides, pads = self._windows(node, weight[2:], group=...)
        size = tuple((shape[n + 2] + pads[n] + pads[n + 2] - weight[n + 2]) // strides[n] + 1
                     for n in (0, 1))
        self.made(node, "conv", (shape[0], weight[0], *size), x=self.called(node.inputs[0]),
                  weight=self.called(node.inputs[1]), strides=strides, pad_type=("custom",),
                  pad=[pads[0], pads[2], pads[1], pads[3]], dilations=[1, 1],
                  groups=np.int32(node.settings.get("group") or 1), **self._bias(node))

    def _convtranspose(self, node: _Node) -> None:
        weight = self.told(node, 1)
        assert weight is not None
        shape, strides, pads = self._windows(node, weight.shape[2:], group=1, output_padding=...)
        more = node.settings.get("output_padding") or [0, 0]
        # Rows added after the last are rows not taken away there.
        after = [pads[n + 2] - more[n] for n in (0, 1)]
        if min(after) < 0:
            raise Unsupported("a widening that goes past its own edge")
        size = tuple((shape[n + 2] - 1) * strides[n] + weight.shape[n + 2] - pads[n] - after[n]
                     for n in (0, 1))
        self.made(node, "conv_transpose", (shape[0], weight.shape[1], *size),
                  x=self.called(node.inputs[0]), weight=self.called(node.inputs[1]),
                  strides=strides, pad_type=("custom",), pad=[pads[0], after[0], pads[1], after[1]],
                  dilations=[1, 1], groups=np.int32(1), **self._bias(node))

    def _averagepool(self, node: _Node) -> None:
        kernel = node.settings["kernel_shape"]
        shape, strides, pads = self._windows(node, kernel, ceil_mode=0, count_include_pad=...)
        if any(pads):
            raise Unsupported("an average that takes in the edge")
        size = tuple((shape[n + 2] - kernel[n]) // strides[n] + 1 for n in (0, 1))
        self.made(node, "avg_pool", (*shape[:2], *size), x=self.called(node.inputs[0]),
                  kernel_sizes=kernel, strides=strides, pad_type=("valid",), pad=[0, 0, 0, 0],
                  exclude_padding_from_average=np.bool_(True), ceil_mode=np.bool_(False))

    def _pad(self, node: _Node) -> None:
        self.only(node, mode=...)
        mode = {"reflect": "reflect", "edge": "replicate"}.get(node.settings.get("mode", "constant"))
        pads, shape = self.told(node, 1), self.shape(node.inputs[0])
        if mode is None or pads is None or len(node.inputs) > 3:
            raise Unsupported("an edge of another kind")
        before, after = pads.reshape(2, -1).tolist()
        if len(before) != 4 or len(shape) != 4 or any(before[:2] + after[:2]) or min(before + after) < 0:
            raise Unsupported("an edge round something other than a map")
        self.made(node, "pad", tuple(n + a + b for n, a, b in zip(shape, before, after)),
                  x=self.called(node.inputs[0]), pad=[before[2], after[2], before[3], after[3]],
                  mode=(mode,), constant_val=np.float32(0))

    def _resize(self, node: _Node) -> None:
        settings, shape = node.settings, self.shape(node.inputs[0])
        self.only(node, mode=..., nearest_mode=..., coordinate_transformation_mode="half_pixel",
                  cubic_coeff_a=...)
        scales, sizes = self.told(node, 2), self.told(node, 3)
        if sizes is not None and sizes.size:
            to = [int(n) for n in sizes]
        elif scales is not None and scales.size:
            to = [int(np.floor(n * float(scale))) for n, scale in zip(shape, scales)]
        else:
            raise Unsupported("a resizing told no size")
        if len(shape) != 4 or len(to) != 4 or tuple(to[:2]) != shape[:2]:
            raise Unsupported("a resizing of something other than a map")
        by = [Fraction(new, old) for new, old in zip(to[2:], shape[2:])]
        if scales is not None and scales.size and any(
                float(scale) != float(part) for scale, part in zip(scales[2:], by)):
            raise Unsupported("a resizing that does not come out even")
        x, out = self.called(node.inputs[0]), tuple(to)
        if settings.get("mode") == "nearest":
            # Whichever way halves are rounded, a whole number of times larger
            # repeats each value: no point falls half way between two.
            if any(part.denominator != 1 or part.numerator % 2 for part in by):
                raise Unsupported("a resizing by an uneven amount")
            self.made(node, "upsample_nearest_neighbor", out, x=x,
                      scale_factor_height=np.int32(int(by[0])),
                      scale_factor_width=np.int32(int(by[1])))
        elif settings.get("mode") == "linear" and by == [Fraction(1, 2)] * 2:
            # Each new point falls in the middle of four old ones.
            self.made(node, "avg_pool", out, x=x, kernel_sizes=[2, 2], strides=[2, 2],
                      pad_type=("valid",), pad=[0, 0, 0, 0],
                      exclude_padding_from_average=np.bool_(True), ceil_mode=np.bool_(False))
        elif settings.get("mode") == "linear" and all(part.denominator == 1 for part in by):
            self.made(node, "upsample_bilinear", out, x=x,
                      scale_factor_height=np.float32(int(by[0])),
                      scale_factor_width=np.float32(int(by[1])), align_corners=np.bool_(False))
        else:
            raise Unsupported("a resizing of another kind")

    def _depthtospace(self, node: _Node) -> None:
        self.only(node, blocksize=..., mode="CRD")
        if node.settings.get("mode") != "CRD":
            raise Unsupported("channels laid out in another order")
        by = int(node.settings["blocksize"])
        batch, channels, height, width = self.shape(node.inputs[0])
        self.made(node, "pixel_shuffle", (batch, channels // (by * by), height * by, width * by),
                  x=self.called(node.inputs[0]), upscale_factor=np.int32(by))

    # -- moving things about ------------------------------------------------

    def _shaped(self, node: _Node, shape: Shape) -> None:
        self.made(node, "reshape", shape, x=self.called(node.inputs[0]), shape=shape)

    def _reshape(self, node: _Node) -> None:
        self.only(node, allowzero=0)
        self._shaped(node, _told_shape(self.shape(node.inputs[0]), self.told(node, 1)))

    def _flatten(self, node: _Node) -> None:
        self.only(node, axis=...)
        shape, axis = self.shape(node.inputs[0]), int(node.settings.get("axis", 1))
        self._shaped(node, (int(np.prod(shape[:axis])), int(np.prod(shape[axis:]))))

    def _unsqueeze(self, node: _Node) -> None:
        axes = _axes(node, [None, self.told(node, 1)])
        self._shaped(node, _wider(self.shape(node.inputs[0]), axes or []))

    def _squeeze(self, node: _Node) -> None:
        axes = _axes(node, [None, self.told(node, 1)])
        self._shaped(node, _narrower(self.shape(node.inputs[0]), axes))

    def _transpose(self, node: _Node) -> None:
        shape = self.shape(node.inputs[0])
        perm = node.settings.get("perm") or list(range(len(shape)))[::-1]
        self.made(node, "transpose", tuple(shape[n] for n in perm),
                  x=self.called(node.inputs[0]), perm=perm)

    def _concat(self, node: _Node) -> None:
        shapes = [self.shape(name) for name in node.inputs]
        axis = int(node.settings["axis"]) % len(shapes[0])
        shape = list(shapes[0])
        shape[axis] = sum(one[axis] for one in shapes)
        self.made(node, "concat", tuple(shape), values=[self.called(n) for n in node.inputs],
                  axis=np.int32(axis), interleave=np.bool_(False))

    def _cut(self, node: _Node, where: Sequence[slice], squeeze: int | None = None,
             at: int = 0) -> None:
        shape = self.shape(node.inputs[0])
        rows = [range(*part.indices(size)) for part, size in zip(where, shape)]
        if not all(rows):
            raise Unsupported("a slice with nothing in it")
        out = tuple(len(row) for axis, row in enumerate(rows) if axis != squeeze)
        # A slice taken backwards is the same one taken forwards, then turned.
        turned = [axis for axis, row in enumerate(rows) if row.step < 0]
        ahead = [row[::-1] if row.step < 0 else row for row in rows]
        name = self.line(
            "slice_by_index", out, x=self.called(node.inputs[0]),
            begin=[row[0] for row in ahead], end=[row[-1] + 1 for row in ahead],
            stride=[row.step for row in ahead],
            squeeze_mask=np.asarray([axis == squeeze for axis in range(len(shape))]))
        if turned:
            name = self.line("reverse", out, x=name, axes=turned)
        self.keep(node, name, out, at)

    def _slice(self, node: _Node) -> None:
        told = [self.told(node, at) for at in range(1, len(node.inputs))]
        self._cut(node, _slices(len(self.shape(node.inputs[0])), *told))

    def _gather(self, node: _Node) -> None:
        which, shape = self.told(node, 1), self.shape(node.inputs[0])
        if which is None or which.ndim:
            raise Unsupported("a choice of several rows")
        axis = int(node.settings.get("axis") or 0) % len(shape)
        row = int(which) % shape[axis]
        self._cut(node, [slice(row, row + 1) if at == axis else slice(None)
                         for at in range(len(shape))], squeeze=axis)

    def _split(self, node: _Node) -> None:
        self.only(node, axis=...)
        shape, sizes = self.shape(node.inputs[0]), self.told(node, 1)
        axis = int(node.settings.get("axis") or 0) % len(shape)
        if sizes is None or len(sizes) != len(node.outputs) or int(sizes.sum()) != shape[axis]:
            raise Unsupported("a split told no sizes")
        start = 0
        for at, size in enumerate(int(n) for n in sizes):
            self._cut(node, [slice(start, start + size) if n == axis else slice(None)
                             for n in range(len(shape))], at=at)
            start += size

    def _tile(self, node: _Node) -> None:
        reps, shape = self.told(node, 1), self.shape(node.inputs[0])
        assert reps is not None
        self.made(node, "tile", tuple(n * int(by) for n, by in zip(shape, reps)),
                  x=self.called(node.inputs[0]), reps=[int(n) for n in reps])

    def _expand(self, node: _Node) -> None:
        to, shape = self.told(node, 1), self.shape(node.inputs[0])
        assert to is not None
        self.made(node, "add", np.broadcast_shapes(shape, tuple(int(n) for n in to)),
                  x=self.called(node.inputs[0]),
                  y=self.table(np.zeros([int(n) for n in to], "float32")))


def convert(source: Path | str, shapes: Mapping[str, Shape], package: Path) -> dict[str, Any]:
    """The ONNX model at *source*, for inputs of exactly *shapes*, written as
    a Core ML package (a folder) at *package*. Answers what each input and
    output is called in it."""
    nodes, weights, inputs, outputs = _read(Path(source))
    if len(inputs) == len(shapes) == 1:
        shapes = {inputs[0]: next(iter(shapes.values()))}      # the only one, whatever its name
    if sorted(inputs) != sorted(shapes):
        raise Unsupported(f"it takes {', '.join(inputs)}, not {', '.join(shapes)}")
    shapes = {name: tuple(int(n) for n in shapes[name]) for name in inputs}
    with finish(package, shapes) as (store, done):
        writer = _Writer(nodes, weights, shapes, store)
        writer.write()
        return done(writer, outputs)


@contextlib.contextmanager
def finish(package: Path, shapes: Mapping[str, Shape]) -> Iterator[tuple[_Weights, Callable]]:
    """The Core ML package (a folder) at *package*, for inputs of *shapes*:
    the weights file its writer fills, and what to call with the writer and
    the names of its answers once every operation is written."""
    inside = package / "Data" / "com.apple.CoreML"
    (inside / "weights").mkdir(parents=True)

    def done(writer: _Writer, outputs: Sequence[str]) -> dict[str, Any]:
        ends = []
        for name in outputs:
            if name not in writer.names:
                raise Unsupported("an answer that does not depend on the picture")
            # Its own line, so an answer is never also an input or another answer.
            ends.append(writer.line("identity", writer.shape(name), x=writer.names[name]))
        writer.store.finish()
        block = b"".join(_part(2, name) for name in ends) + b"".join(
            _part(3, line) for line in writer.lines)
        function = b"".join(_part(1, _part(1, writer.names[name]) + _part(2, _type(FLOAT, shape)))
                            for name, shape in shapes.items())
        function += _part(2, OPSET) + _entry(3, OPSET, block)
        program = _int(1, 1) + _entry(2, "main", function)
        description = b"".join(_described(1, writer.names[name], shape)
                               for name, shape in shapes.items())
        description += b"".join(_described(10, end, writer.shape(name))
                                for end, name in zip(ends, outputs))
        (inside / "model.mlmodel").write_bytes(
            _int(1, SPECIFICATION) + _part(2, description) + _part(502, program))
        items = {"model": "com.apple.CoreML/model.mlmodel", "weights": "com.apple.CoreML/weights"}
        (package / "Manifest.json").write_text(json.dumps({
            "fileFormatVersion": "1.0.0", "rootModelIdentifier": "model",
            "itemInfoEntries": {key: {"author": "com.apple.CoreML", "description": key,
                                      "name": path.rsplit("/", 1)[1], "path": path}
                                for key, path in items.items()}}), encoding="utf-8")
        return {"inputs": {name: writer.names[name] for name in shapes}, "outputs": ends}

    with open(inside / "weights" / "weight.bin", "wb") as file:
        yield _Weights(file), done


# ---------------------------------------------------------------------------
# Kept on this Mac, and run
# ---------------------------------------------------------------------------

def forget(source: Path | str) -> None:
    """Remove what was made here of the ONNX model at *source*, which is as
    large as the model itself: called when the model is deleted."""
    from . import apple                                        # noqa: PLC0415
    made = []
    for notes in _folder().glob(f"{Path(source).stem}-*/answers.json"):
        try:
            told = json.loads(notes.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(told, dict) and told.get("source") == str(Path(source).absolute()):
            made.append(notes.parent)
    if made:
        apple.end_programs()
    for folder in made:
        shutil.rmtree(folder, ignore_errors=True)


class Program:
    """One ONNX model, run by Core ML. Raises when it cannot be: the model
    holds something unknown, or Core ML would not take what was made of it."""

    def __init__(self, source: Path | str, shapes: Mapping[str, Shape], *,
                 units: str = "gpu", helper: str = "pictures") -> None:
        self.source = Path(source)
        self.shapes = {name: tuple(int(n) for n in shape) for name, shape in shapes.items()}
        #: ``gpu`` (the graphics chip, the processor for what it cannot do),
        #: ``cpu``, or ``all``.
        self.units = units
        #: The helper process that keeps it loaded (:func:`apple.run_program`).
        self.helper = helper
        self.notes: dict[str, Any] = {}
        self.model = self._compiled()

    def _key(self) -> tuple[Any, ...]:
        """What was made of the file, beside the file and the shapes."""
        return ("program", CONVERTER)

    def _write(self, package: Path) -> dict[str, Any]:
        return convert(self.source, self.shapes, package)

    def _compiled(self) -> Path:
        """The compiled program, made now if this Mac has not made it yet."""
        import fcntl                                           # noqa: PLC0415 - macOS only
        from . import apple                                    # noqa: PLC0415

        there = self.source.stat()
        key = hashlib.sha256(repr((
            *self._key(), self.source.name, there.st_size, there.st_mtime_ns,
            sorted(self.shapes.items()))).encode()).hexdigest()[:16]
        folder = _folder() / f"{self.source.stem}-{key}"
        model, notes = folder / "model.mlmodelc", folder / "answers.json"
        folder.mkdir(parents=True, exist_ok=True)
        # Two processes may want it at once: one makes it, the other waits.
        with open(folder / ".lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            if not (model.is_dir() and notes.is_file()):
                log.info("making %s ready for Core ML", self.source.name)
                with tempfile.TemporaryDirectory(dir=folder) as scratch:
                    package = Path(scratch) / "model.mlpackage"
                    package.mkdir()
                    made = self._write(package)
                    made["source"] = str(self.source.absolute())
                    fresh = Path(scratch) / "model.mlmodelc"
                    apple.compile_net(package, fresh)
                    shutil.rmtree(model, ignore_errors=True)
                    fresh.rename(model)
                partial = notes.with_suffix(".partial")
                partial.write_text(json.dumps(made), encoding="utf-8")
                partial.replace(notes)
            self.notes = json.loads(notes.read_text(encoding="utf-8"))
        return model

    def run(self, feeds: Mapping[str, np.ndarray]) -> list[np.ndarray]:
        """The model's answers, in the ONNX model's order, for floats of
        exactly the shapes it was made for."""
        from . import apple                                    # noqa: PLC0415

        given = {}
        called = self.notes["inputs"]
        for name, shape in self.shapes.items():
            values = np.ascontiguousarray(feeds[name], dtype="<f4")
            if values.shape != shape:
                raise ValueError(f"wanted {shape} for {name}, got {values.shape}")
            # A model with one input is asked by whatever name the caller uses.
            given[called[name] if len(called) > 1 else next(iter(called.values()))] = (values.tobytes(), shape)
        found = apple.run_program(self.model, given, units=self.units, keep=self.helper)
        return [np.frombuffer(data, dtype="<f4").reshape(shape)
                for data, shape in (found[name] for name in self.notes["outputs"])]
