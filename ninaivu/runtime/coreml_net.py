"""An ONNX model turned into a Core ML one, and run on the Neural Engine.

Two of Ninaivu's better models are published only as ONNX files, and ONNX
Runtime has no build for the Python this edition runs on. The Mac has its own
way to run a network, Core ML, and it is the one that reaches the Neural
Engine. What was missing is the step between: the converter Apple publishes
(coremltools) has no build for this Python either, and stopped reading ONNX
years ago.

The networks concerned are plain ones, though: convolutions, normalisation,
additions and one or two other layers, a dozen kinds in all. So this reads the
ONNX file and writes the same network in Core ML's own published format, layer
for layer and with the same numbers. Both formats are protocol buffers, a
simple enough encoding to read and write here without a library.

Nothing is guessed: a layer, or a setting of one, that is not known here
raises :class:`Unsupported` instead of being approximated, because a network
that is slightly wrong does not fail, it only answers badly.

The Core ML file is made and compiled once per Mac, into the user's caches
folder, and run by the Swift helper (:mod:`ninaivu.runtime.apple`). The
downloaded ONNX file stays as it is.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import shutil
import struct
import tempfile
from pathlib import Path
from typing import Any, Iterator, Sequence

import numpy as np

log = logging.getLogger(__name__)

__all__ = ["Net", "Unsupported", "convert", "ready"]

#: Part of the compiled model's name, so a change to the conversion below
#: makes it again rather than running yesterday's.
CONVERTER = 1

FLOAT32 = 65568                 # ArrayFeatureType.ArrayDataType.FLOAT32
SPECIFICATION = 4               # layers that keep a tensor's exact shape


class Unsupported(ValueError):
    """The ONNX file holds something this does not know how to say in Core ML."""


# ---------------------------------------------------------------------------
# Protocol buffers, the little of them that is needed
# ---------------------------------------------------------------------------

def _varint(data: memoryview, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, at
        shift += 7


def _fields(data: memoryview) -> Iterator[tuple[int, Any]]:
    """Each field of a message: its number, and its number or bytes."""
    at, end = 0, len(data)
    while at < end:
        key, at = _varint(data, at)
        kind = key & 7
        if kind == 0:
            value, at = _varint(data, at)
        elif kind == 2:
            size, at = _varint(data, at)
            if at + size > end:
                raise Unsupported("the ONNX file is cut short")
            value, at = data[at:at + size], at + size
        elif kind == 5:
            value, at = data[at:at + 4], at + 4
        elif kind == 1:
            value, at = data[at:at + 8], at + 8
        else:
            raise Unsupported("not an ONNX file")
        yield key >> 3, value


def _signed(value: int) -> int:
    return value - (1 << 64) if value >= 1 << 63 else value


def _ints(value: Any) -> list[int]:
    """A repeated integer field's values, packed together or one at a time."""
    if isinstance(value, int):
        return [_signed(value)]
    out, at = [], 0
    while at < len(value):
        number, at = _varint(value, at)
        out.append(_signed(number))
    return out


def _number(value: int) -> bytes:
    value &= (1 << 64) - 1
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _int(field: int, value: int) -> bytes:
    return _number(field << 3) + _number(int(value))


def _packed(field: int, values: Sequence[int]) -> bytes:
    return _part(field, b"".join(_number(int(value)) for value in values))


def _float(field: int, value: float) -> bytes:
    return _number(field << 3 | 5) + struct.pack("<f", value)


def _part(field: int, data: bytes | str) -> bytes:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return _number(field << 3 | 2) + _number(len(data)) + data


# ---------------------------------------------------------------------------
# Reading the ONNX file
# ---------------------------------------------------------------------------

def _tensor(data: memoryview) -> tuple[str, np.ndarray]:
    dims: list[int] = []
    kind, name, raw = 0, "", None
    floats: list[bytes] = []
    whole: list[int] = []
    for field, value in _fields(data):
        if field == 1:
            dims += _ints(value)
        elif field == 2:
            kind = value
        elif field == 4:
            floats.append(bytes(value))
        elif field in (5, 7):
            whole += _ints(value)
        elif field == 8:
            name = bytes(value).decode()
        elif field == 9:
            raw = value
        elif field in (13, 14):
            raise Unsupported("the model keeps its weights in another file")
    if kind == 1:
        flat = np.frombuffer(raw if raw is not None else b"".join(floats), dtype="<f4")
    elif kind == 7:
        flat = (np.frombuffer(raw, dtype="<i8") if raw is not None
                else np.asarray(whole, dtype="int64"))
    elif kind in (6, 9):                                       # int32, and yes or no
        flat = (np.frombuffer(raw, dtype="<i4" if kind == 6 else "?") if raw is not None
                else np.asarray(whole)).astype("int64" if kind == 6 else "bool")
    elif kind == 10:                                           # halves, taken as they are
        flat = (np.frombuffer(raw, dtype="<f2") if raw is not None
                else np.asarray(whole, dtype="<u2").view("<f2")).astype("<f4")
    else:
        raise Unsupported(f"weights of kind {kind}")
    return name, flat.reshape(dims)


class _Node:
    def __init__(self, data: memoryview) -> None:
        self.inputs: list[str] = []
        self.outputs: list[str] = []
        self.op = ""
        self.settings: dict[str, Any] = {}
        for field, value in _fields(data):
            if field == 1:
                self.inputs.append(bytes(value).decode())
            elif field == 2:
                self.outputs.append(bytes(value).decode())
            elif field == 4:
                self.op = bytes(value).decode()
            elif field == 5:
                self._setting(value)

    def _setting(self, data: memoryview) -> None:
        name, found, ints = "", None, []
        for field, value in _fields(data):
            if field == 1:
                name = bytes(value).decode()
            elif field == 2:
                found = struct.unpack("<f", value)[0]
            elif field == 3:
                found = _signed(value)
            elif field == 4:
                found = bytes(value).decode()
            elif field == 5:
                found = _tensor(value)[1]
            elif field in (6, 10, 11):                         # a graph, or several of a thing
                raise Unsupported(f"the setting {name or field} of {self.op}")
            elif field == 8:
                ints += _ints(value)
        self.settings[name] = ints if ints else found


def _read(path: Path) -> tuple[list[_Node], dict[str, np.ndarray], list[str], list[str]]:
    """The model's layers, weights, inputs and outputs."""
    data = memoryview(path.read_bytes())
    graph = next((value for field, value in _fields(data) if field == 7), None)
    if graph is None:
        raise Unsupported("not an ONNX file")
    nodes, weights, inputs, outputs = [], {}, [], []
    for field, value in _fields(graph):
        if field == 1:
            nodes.append(_Node(value))
        elif field == 5:
            name, array = _tensor(value)
            weights[name] = array
        elif field in (11, 12):
            name = next(bytes(v).decode() for f, v in _fields(value) if f == 1)
            (inputs if field == 11 else outputs).append(name)
    return nodes, weights, [name for name in inputs if name not in weights], outputs


# ---------------------------------------------------------------------------
# Writing the Core ML one
# ---------------------------------------------------------------------------

def _weights(field: int, values: np.ndarray) -> bytes:
    return _part(field, _part(1, np.ascontiguousarray(values, dtype="<f4").tobytes()))


def _borders(pads: Sequence[int]) -> bytes:
    top, left, bottom, right = pads
    edges = b"".join(_part(10, _int(1, start) + _int(2, end))
                     for start, end in ((top, bottom), (left, right)))
    return _part(1, edges)


class _Writer:
    """The layers written so far, and the shape of everything they made.

    Shapes leave the batch out: ``(channels, height, width)`` or ``(values,)``.
    """

    def __init__(self, nodes: list[_Node], weights: dict[str, np.ndarray],
                 source: str, shape: tuple[int, int, int]) -> None:
        self.nodes = nodes
        self.weights = weights
        self.shapes: dict[str, tuple[int, ...]] = {source: shape}
        #: What an ONNX name is called in the Core ML network, where a layer
        #: was folded into the one before it.
        self.names: dict[str, str] = {}
        self.layers: list[bytes] = []
        #: ONNX outputs that are a map of values laid out as rows, and how
        #: many values a row has (see :meth:`_rows`).
        self.rows: dict[str, int] = {}
        self.used: dict[str, list[_Node]] = {}
        for node in nodes:
            for name in node.inputs:
                self.used.setdefault(name, []).append(node)
        #: Results that are only the sizes a Resize is told: whole numbers,
        #: known beforehand here because the input's size is fixed.
        self.sizes: set[str] = set()
        self._folded: set[int] = set()

    def called(self, name: str) -> str:
        while name in self.names:
            name = self.names[name]
        return name

    def layer(self, node: _Node, field: int, params: bytes, shape: tuple[int, ...],
              inputs: Sequence[str] | None = None, output: str | None = None) -> None:
        output = output or node.outputs[0]
        self.layers.append(
            _part(1, f"{node.op}_{output}")
            + b"".join(_part(2, self.called(name)) for name in (inputs or node.inputs[:1]))
            + _part(3, output) + _part(field, params))
        self.shapes[output] = shape

    def write(self) -> None:
        for node in self.nodes:
            if id(node) in self._folded:
                continue
            if self._only_sizes(node):
                self.sizes.update(node.outputs)
                continue
            how = getattr(self, f"_{node.op.lower()}", None)
            if how is None:
                raise Unsupported(f"the layer {node.op}")
            how(node)

    def _only_sizes(self, node: _Node) -> bool:
        if node.op == "Shape":
            return True
        return (node.op in ("Gather", "Unsqueeze", "Slice", "Concat", "Cast")
                and all(name in self.sizes or name in self.weights for name in node.inputs))

    def _windows(self, node: _Node) -> tuple[list[int], list[int], list[int]]:
        settings = node.settings
        if settings.get("auto_pad", "NOTSET") not in ("NOTSET", "VALID"):
            raise Unsupported(f"{node.op} with auto_pad")
        return (settings["kernel_shape"], settings.get("strides") or [1, 1],
                settings.get("pads") or [0, 0, 0, 0])

    @staticmethod
    def _after(size: Sequence[int], kernel: Sequence[int], strides: Sequence[int],
               pads: Sequence[int]) -> tuple[int, int]:
        return tuple((size[n] + pads[n] + pads[n + 2] - kernel[n]) // strides[n] + 1
                     for n in (0, 1))                        # type: ignore[return-value]

    def _conv(self, node: _Node) -> None:
        kernel, strides, pads = self._windows(node)
        if set(node.settings.get("dilations") or [1]) != {1}:
            raise Unsupported("a dilated convolution")
        weight = self.weights[node.inputs[1]]
        groups = int(node.settings.get("group") or 1)
        bias = self.weights[node.inputs[2]] if len(node.inputs) > 2 else None
        params = (_int(1, weight.shape[0]) + _int(2, weight.shape[1]) + _int(10, groups)
                  + _packed(20, kernel) + _packed(30, strides) + _part(50, _borders(pads))
                  + _int(70, bias is not None) + _weights(90, weight))
        if bias is not None:
            params += _weights(91, bias)
        size = self.shapes[self.called(node.inputs[0])][1:]
        self.layer(node, 100, params,
                   (weight.shape[0], *self._after(size, kernel, strides, pads)))

    def _pool(self, node: _Node, kind: int) -> None:
        kernel, strides, pads = self._windows(node)
        channels, *size = self.shapes[self.called(node.inputs[0])]
        if any(pads) or any((size[n] - kernel[n]) % strides[n] for n in (0, 1)):
            # Then rounding up or down, and whether the edge counts, matter.
            raise Unsupported("a pooling window that does not fit evenly")
        self.layer(node, 120, _int(1, kind) + _packed(10, kernel) + _packed(20, strides)
                   + _part(30, _borders(pads)), (channels, *self._after(size, kernel, strides, pads)))

    def _maxpool(self, node: _Node) -> None:
        self._pool(node, 0)

    def _averagepool(self, node: _Node) -> None:
        self._pool(node, 1)

    def _same(self, node: _Node, field: int, params: bytes) -> None:
        self.layer(node, field, params, self.shapes[self.called(node.inputs[0])])

    def _relu(self, node: _Node) -> None:
        self._same(node, 130, _part(10, b""))

    def _prelu(self, node: _Node) -> None:
        self._same(node, 130, _part(25, _weights(1, self.weights[node.inputs[1]].reshape(-1))))

    def _sigmoid(self, node: _Node) -> None:
        name = node.inputs[0]
        self._same(node, 130, _part(40, b""))
        if name in self.rows:
            self.rows[node.outputs[0]] = self.rows[name]

    def _batchnormalization(self, node: _Node) -> None:
        gamma, beta, mean, variance = (self.weights[name] for name in node.inputs[1:5])
        epsilon = float(node.settings.get("epsilon") or 1e-5)
        self._same(node, 160, _int(1, gamma.size) + _float(10, epsilon) + _weights(15, gamma)
                   + _weights(16, beta) + _weights(17, mean) + _weights(18, variance))

    def _add(self, node: _Node) -> None:
        shapes = {self.shapes.get(self.called(name)) for name in node.inputs}
        if len(shapes) != 1 or None in shapes:
            raise Unsupported("an addition of two different shapes")
        self.layer(node, 880, b"", shapes.pop(), inputs=node.inputs)    # type: ignore[arg-type]

    def _mul(self, node: _Node) -> None:
        factor = self.weights.get(node.inputs[1])
        if factor is None or factor.size != 1:
            raise Unsupported("a multiplication by more than one number")
        self._same(node, 130, _part(5, _float(1, float(factor.reshape(-1)[0]))))

    def _resize(self, node: _Node) -> None:
        """Twice the size, each value repeated: the only resizing known here."""
        settings = node.settings
        if (settings.get("mode") != "nearest" or settings.get("nearest_mode") != "floor"
                or settings.get("coordinate_transformation_mode") != "asymmetric"):
            raise Unsupported("a resizing that is not plain doubling")
        channels, height, width = self.shapes[self.called(node.inputs[0])]
        # The size asked for is worked out as the network runs, from the map
        # it is about to be added to; that addition refuses any other size.
        self.layer(node, 210, _packed(1, [2, 2]) + _int(5, 0), (channels, height * 2, width * 2))

    def _transpose(self, node: _Node) -> None:
        """A map moved to height, width, channels: half of :meth:`_reshape`,
        and done by the reader of the answer rather than by the network."""
        after = self.used.get(node.outputs[0], [])
        if node.settings.get("perm") != [2, 3, 0, 1] or [n.op for n in after] != ["Reshape"]:
            raise Unsupported("a transposition")
        self.names[node.outputs[0]] = node.inputs[0]

    def _reshape(self, node: _Node) -> None:
        made = next((n for n in self.nodes if node.inputs[0] in n.outputs), None)
        shape = [int(n) for n in self.weights[node.inputs[1]].reshape(-1)]
        if made is None or made.op != "Transpose" or len(shape) != 2 or shape[0] != -1:
            raise Unsupported("a reshaping")
        self.names[node.outputs[0]] = node.inputs[0]
        self.rows[node.outputs[0]] = shape[1]

    def _flatten(self, node: _Node) -> None:
        shape = self.shapes[self.called(node.inputs[0])]
        if node.settings.get("axis", 1) != 1:
            raise Unsupported("a flattening along another axis")
        self.layer(node, 1130, _int(1, 1), (int(np.prod(shape)),))

    def _gemm(self, node: _Node) -> None:
        settings = node.settings
        if (settings.get("alpha", 1.0) != 1.0 or settings.get("beta", 1.0) != 1.0
                or settings.get("transA") or settings.get("transB") != 1):
            raise Unsupported("a matrix product of another kind")
        weight = self.weights[node.inputs[1]].astype("float64")
        bias = self.weights[node.inputs[2]].astype("float64")
        output = node.outputs[0]
        after = self.used.get(output, [])
        if [n.op for n in after] == ["BatchNormalization"]:
            # Core ML normalises maps, not rows of values; on a row it is one
            # more scale and shift, so it goes into the product's own.
            norm = after[0]
            gamma, beta, mean, variance = (self.weights[name].astype("float64")
                                           for name in norm.inputs[1:5])
            scale = gamma / np.sqrt(variance + float(norm.settings.get("epsilon") or 1e-5))
            weight, bias = weight * scale[:, None], (bias - mean) * scale + beta
            output = norm.outputs[0]
            self._folded.add(id(norm))
        self.layer(node, 140, _int(1, weight.shape[1]) + _int(2, weight.shape[0]) + _int(10, 1)
                   + _weights(20, weight) + _weights(21, bias), (weight.shape[0],), output=output)


def _described(field: int, name: str, shape: Sequence[int]) -> bytes:
    array = _packed(1, shape) + _int(2, FLOAT32)
    return _part(field, _part(1, name) + _part(3, _part(5, array)))


def convert(source: Path | str, shape: tuple[int, int, int]) -> tuple[bytes, list[dict[str, Any]]]:
    """The ONNX model at *source*, for one picture of *shape* (channels,
    height, width), as a Core ML model file, and what it answers with: each
    output's name in both files, and the values in a row where the ONNX model
    gives rows rather than a map (0 where it does not)."""
    nodes, weights, inputs, outputs = _read(Path(source))
    if len(inputs) != 1:
        raise Unsupported("more than one input")
    writer = _Writer(nodes, weights, inputs[0], shape)
    writer.write()
    answers = [{"name": name, "layer": writer.called(name), "row": writer.rows.get(name, 0)}
               for name in outputs]
    description = _described(1, inputs[0], (1, *shape)) + b"".join(
        _described(10, answer["layer"], (1, *writer.shapes[answer["layer"]])) for answer in answers)
    network = b"".join(_part(1, layer) for layer in writer.layers) + _int(5, 1)   # exact shapes
    return _int(1, SPECIFICATION) + _part(2, description) + _part(500, network), answers


# ---------------------------------------------------------------------------
# Kept on this Mac, and run
# ---------------------------------------------------------------------------

def _folder() -> Path:
    told = os.environ.get("NINAIVU_APPLE_CACHE", "").strip()
    if told:
        return Path(told).expanduser() / "coreml"
    return Path.home() / "Library" / "Caches" / "Ninaivu" / "coreml"


def ready() -> bool:
    """Whether this process can run a Core ML model at all."""
    from . import apple                                        # noqa: PLC0415
    return apple.can("net")


class Net:
    """One ONNX model, run by Core ML. Raises when it cannot be: the model
    holds something unknown, or Core ML would not take what was made of it."""

    def __init__(self, source: Path | str, shape: tuple[int, int, int], *,
                 units: str = "all") -> None:
        self.source = Path(source)
        self.shape = tuple(int(n) for n in shape)
        #: ``all`` (the Neural Engine where it can), ``gpu`` or ``cpu``.
        self.units = units
        self.answers: list[dict[str, Any]] = []
        self.model = self._compiled()

    def _compiled(self) -> Path:
        """The compiled model, made now if this Mac has not made it yet."""
        import fcntl                                           # noqa: PLC0415 - macOS only
        import json                                            # noqa: PLC0415
        from . import apple                                    # noqa: PLC0415

        there = self.source.stat()
        key = hashlib.sha256(repr((CONVERTER, self.source.name, there.st_size,
                                   there.st_mtime_ns, self.shape)).encode()).hexdigest()[:16]
        folder = _folder() / f"{self.source.stem}-{key}"
        model, notes = folder / "model.mlmodelc", folder / "answers.json"
        folder.mkdir(parents=True, exist_ok=True)
        # Every engine worker wants it at once: one makes it, the rest wait.
        with open(folder / ".lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            if not (model.is_dir() and notes.is_file()):
                log.info("making %s ready for the Neural Engine", self.source.name)
                made, answers = convert(self.source, self.shape)          # type: ignore[arg-type]
                with tempfile.TemporaryDirectory(dir=folder) as scratch:
                    plain = Path(scratch) / "model.mlmodel"
                    plain.write_bytes(made)
                    fresh = Path(scratch) / "model.mlmodelc"
                    apple.compile_net(plain, fresh)
                    shutil.rmtree(model, ignore_errors=True)
                    fresh.rename(model)
                partial = notes.with_suffix(".partial")
                partial.write_text(json.dumps(answers), encoding="utf-8")
                partial.replace(notes)
            self.answers = json.loads(notes.read_text(encoding="utf-8"))
        return model

    def run(self, picture: np.ndarray, *, scale: float, bias: float) -> list[np.ndarray]:
        """The network's answers for one picture, in the ONNX model's order
        and layout. *picture* is ``uint8`` in the network's shape; each value
        goes in as ``value * scale + bias``."""
        from . import apple                                    # noqa: PLC0415

        if picture.dtype != np.uint8 or picture.shape != self.shape:
            raise ValueError(f"wanted {self.shape} whole bytes, got {picture.shape} {picture.dtype}")
        found = apple.run_net(self.model, base64.b64encode(np.ascontiguousarray(picture)).decode(),
                              (1, *self.shape), scale=scale, bias=bias, units=self.units)
        out = []
        for answer in self.answers:
            data, shape = found[answer["layer"]]
            values = np.frombuffer(data, dtype="<f4").reshape(shape)
            if answer["row"]:
                values = values[0].transpose(1, 2, 0).reshape(-1, answer["row"])
            out.append(values)
        return out
