"""SigLIP 2, the model behind search by description, run by Core ML.

The model is downloaded as PyTorch weights (media/model_catalog.py), and
PyTorch, open_clip and transformers, which would run it, are about 2 GB that
the released app does not carry. Search by description worked in a checkout,
which had them, and went off for the family the day they moved to the app.

A Mac needs none of the three. The model is two plain transformers, one that
looks at a picture and one that reads a sentence, so both are written here as
Core ML programs (:mod:`ninaivu.runtime.coreml_program`) straight from the
downloaded weights, operation for operation as open_clip and timm run them and
in the same 32-bit floats. The vectors are the same to within rounding (a
cosine above 0.9999), so a library indexed through PyTorch is searched as it
is: nothing is indexed again.

Two parts stay in Python. The table of 256,000 word pieces, half of the file,
is read a row at a time from the weights instead of being copied into a
program; and cutting a sentence into those pieces is done by :class:`Words`,
from the tokenizer file that came with the model.
"""

from __future__ import annotations

import html
import json
import logging
import string
import struct
import unicodedata
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .coreml_net import Unsupported
from .coreml_program import Program, Shape, _Writer, finish, ready

log = logging.getLogger(__name__)

__all__ = ["SigLip", "Words", "ready"]

WEIGHTS, TOKENIZER = "open_clip_model.safetensors", "tokenizer.json"
#: The sides of the picture, of the squares it is cut into, and so how many.
SIDE, PATCH = 224, 16
SQUARES = (SIDE // PATCH) ** 2
WIDTH, HEADS, LAYERS, LENGTH = 768, 12, 12, 64
#: Pictures, or sentences, a program takes at once: what a scan brings
#: together. A single one goes as sixteen too. That is 59 ms for a picture and
#: 19 ms for a question on an M5 Max, and a program of its own for one, which
#: took 7 and 4, would put another 700 MB on the disk.
BATCH = 16


# ---------------------------------------------------------------------------
# The downloaded weights
# ---------------------------------------------------------------------------

class Tables:
    """A safetensors file: a list of what is in it, then the tables, read
    from the disk only as they are used."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with open(path, "rb") as file:
            size = struct.unpack("<Q", file.read(8))[0]
            if size > 1 << 26:
                raise Unsupported("not a safetensors file")
            self.told = json.loads(file.read(size))
        self.start = 8 + size

    def __call__(self, name: str) -> np.ndarray:
        told = self.told.get(name)
        if told is None or told["dtype"] != "F32":
            raise Unsupported(f"the weights have no {name} in 32-bit floats")
        shape = tuple(int(n) for n in told["shape"])
        return np.memmap(self.path, dtype="<f4", mode="r",
                         offset=self.start + int(told["data_offsets"][0]), shape=shape or (1,))


# ---------------------------------------------------------------------------
# The two programs
# ---------------------------------------------------------------------------

class _Transformer:
    """The operations of a transformer, on a program being written."""

    def __init__(self, writer: _Writer, tables: Tables, batch: int) -> None:
        self.writer, self.tables, self.batch = writer, tables, batch

    def table(self, name: str, part: slice = slice(None)) -> str:
        return self.writer.table(np.asarray(self.tables(name)[part]))

    def linear(self, x: str, name: str, rows: int, wide: int, part: slice = slice(None)) -> str:
        return self.writer.line("linear", (self.batch, rows, wide), x=x,
                                weight=self.table(f"{name}weight", part),
                                bias=self.table(f"{name}bias", part))

    def norm(self, x: str, name: str, rows: int) -> str:
        return self.writer.line("layer_norm", (self.batch, rows, WIDTH), x=x, axes=[-1],
                                gamma=self.table(f"{name}.weight"), beta=self.table(f"{name}.bias"),
                                epsilon=np.float32(1e-6))

    def add(self, x: str, y: str, rows: int) -> str:
        return self.writer.line("add", (self.batch, rows, WIDTH), x=x, y=y)

    def mlp(self, x: str, first: str, second: str, rows: int, gelu: str) -> str:
        wide: Shape = (self.batch, rows, WIDTH * 4)
        x = self.linear(x, f"{first}.", rows, WIDTH * 4)
        x = self.writer.line("gelu", wide, x=x, mode=(gelu,))
        return self.linear(x, f"{second}.", rows, WIDTH)

    def heads(self, x: str, rows: int) -> str:
        """Each row's values dealt out to the heads: batch, head, row, value."""
        split = (self.batch, rows, HEADS, WIDTH // HEADS)
        x = self.writer.line("reshape", split, x=x, shape=split)
        return self.writer.line("transpose", (self.batch, HEADS, rows, WIDTH // HEADS), x=x,
                                perm=[0, 2, 1, 3])

    def attention(self, q: str, k: str, v: str, asking: int, rows: int) -> str:
        """What each asking row takes from every row, before the last product."""
        line, no, yes = self.writer.line, np.bool_(False), np.bool_(True)
        q = line("mul", (self.batch, HEADS, asking, WIDTH // HEADS), x=self.heads(q, asking),
                 y=np.float32((WIDTH // HEADS) ** -0.5))
        scores = line("matmul", (self.batch, HEADS, asking, rows), x=q, y=self.heads(k, rows),
                      transpose_x=no, transpose_y=yes)
        scores = line("softmax", (self.batch, HEADS, asking, rows), x=scores, axis=np.int32(-1))
        out = line("matmul", (self.batch, HEADS, asking, WIDTH // HEADS), x=scores,
                   y=self.heads(v, rows), transpose_x=no, transpose_y=no)
        out = line("transpose", (self.batch, asking, HEADS, WIDTH // HEADS), x=out, perm=[0, 2, 1, 3])
        together = (self.batch, asking, WIDTH)
        return line("reshape", together, x=out, shape=together)

    def block(self, x: str, rows: int, names: Sequence[str], gelu: str) -> str:
        """One layer: *names* are its two normalisations, the product that
        makes question, key and value, the one after them, and the two of its
        last part."""
        first, second, qkv, out, wider, narrower = names
        before = self.norm(x, first, rows)
        q, k, v = (self.linear(before, qkv, rows, WIDTH, slice(at * WIDTH, (at + 1) * WIDTH))
                   for at in range(3))
        x = self.add(x, self.linear(self.attention(q, k, v, rows, rows), out, rows, WIDTH), rows)
        return self.add(x, self.mlp(self.norm(x, second, rows), wider, narrower, rows, gelu), rows)


def _picture(net: _Transformer, x: str) -> str:
    """timm's vit_base_patch16_siglip_224, which pools by one learned question."""
    line, across = net.writer.line, SIDE // PATCH
    x = line("conv", (net.batch, WIDTH, across, across), x=x,
             weight=net.table("visual.trunk.patch_embed.proj.weight"),
             bias=net.table("visual.trunk.patch_embed.proj.bias"), strides=[PATCH, PATCH],
             pad_type=("valid",), pad=[0, 0, 0, 0], dilations=[1, 1], groups=np.int32(1))
    flat = (net.batch, WIDTH, SQUARES)
    x = line("reshape", flat, x=x, shape=flat)
    x = line("transpose", (net.batch, SQUARES, WIDTH), x=x, perm=[0, 2, 1])
    x = net.add(x, net.table("visual.trunk.pos_embed"), SQUARES)
    for at in range(LAYERS):
        name = f"visual.trunk.blocks.{at}"
        x = net.block(x, SQUARES, (f"{name}.norm1", f"{name}.norm2", f"{name}.attn.qkv.",
                                   f"{name}.attn.proj.", f"{name}.mlp.fc1", f"{name}.mlp.fc2"),
                      "EXACT")
    x = net.norm(x, "visual.trunk.norm", SQUARES)
    pool = "visual.trunk.attn_pool"
    # The question is the same for every picture, so it is worked out now.
    asked = (np.asarray(net.tables(f"{pool}.latent"), "float64")
             @ np.asarray(net.tables(f"{pool}.q.weight"), "float64").T
             + np.asarray(net.tables(f"{pool}.q.bias"), "float64")).astype("float32")
    q = net.writer.table(np.repeat(asked, net.batch, axis=0))
    k, v = (net.linear(x, f"{pool}.kv.", SQUARES, WIDTH, slice(at * WIDTH, (at + 1) * WIDTH))
            for at in range(2))
    x = net.linear(net.attention(q, k, v, 1, SQUARES), f"{pool}.proj.", 1, WIDTH)
    x = net.add(x, net.mlp(net.norm(x, f"{pool}.norm", 1), f"{pool}.mlp.fc1", f"{pool}.mlp.fc2",
                           1, "EXACT"), 1)
    return line("reshape", (net.batch, WIDTH), x=x, shape=[net.batch, WIDTH])


def _sentence(net: _Transformer, x: str) -> str:
    """open_clip's text half: every piece sees every other, and the last
    place, a filler for all but the longest sentences, is the answer."""
    x = net.writer.line("add", (net.batch, LENGTH, WIDTH), x=x,
                        y=net.writer.table(np.asarray(net.tables("text.positional_embedding"))[None]))
    for at in range(LAYERS):
        name = f"text.transformer.resblocks.{at}"
        x = net.block(x, LENGTH, (f"{name}.ln_1", f"{name}.ln_2", f"{name}.attn.in_proj_",
                                  f"{name}.attn.out_proj.", f"{name}.mlp.c_fc",
                                  f"{name}.mlp.c_proj"), "TANH_APPROXIMATION")
    x = net.norm(x, "text.ln_final", LENGTH)
    x = net.writer.line("slice_by_index", (net.batch, 1, WIDTH), x=x, begin=[0, LENGTH - 1, 0],
                        end=[net.batch, LENGTH, WIDTH], stride=[1, 1, 1],
                        squeeze_mask=np.asarray([False, False, False]))
    x = net.linear(x, "text.text_projection.", 1, WIDTH)
    return net.writer.line("reshape", (net.batch, WIDTH), x=x, shape=[net.batch, WIDTH])


class Half(Program):
    """One half of the model, for :data:`BATCH` pictures or sentences at once."""

    #: Part of the compiled program's name: raise it when what is written
    #: above changes.
    VERSION = 1

    def __init__(self, source: Path, half: str, *, units: str = "gpu") -> None:
        self.half = half
        shape = (BATCH, 3, SIDE, SIDE) if half == "picture" else (BATCH, LENGTH, WIDTH)
        super().__init__(source, {half: shape}, units=units, helper="search")

    def _key(self) -> tuple[Any, ...]:
        return ("siglip", self.VERSION)

    def _write(self, package: Path) -> dict[str, Any]:
        write = _picture if self.half == "picture" else _sentence
        with finish(package, self.shapes) as (store, done):
            writer = _Writer([], {}, self.shapes, store)
            made = write(_Transformer(writer, Tables(self.source), BATCH),
                         writer.names[self.half])
            writer.names["vector"], writer.shapes["vector"] = made, (BATCH, WIDTH)
            return done(writer, ["vector"])


# ---------------------------------------------------------------------------
# A sentence cut into the model's word pieces
# ---------------------------------------------------------------------------

_PLAIN = str.maketrans({**{chr(at): unicodedata.normalize("NFKC", chr(at))      # full width, and joined fi
                           for at in (*range(0xFF01, 0xFF5F), 0x3000, *range(0xFB00, 0xFB07))},
                        **dict.fromkeys("\u2018\u2019\u201a\u201b\u02bc", "'"),
                        **dict.fromkeys("\u201c\u201d\u201e\u201f", '"')})
_NO_PUNCTUATION = str.maketrans("", "", string.punctuation)


def plain(text: str) -> str:
    """*text* as the model was trained to read it: in lower case, without
    punctuation, one space between words. open_clip has ftfy mend the text
    first; of that, what a keyboard produces is done here: curly quotes made
    straight, wide and joined letters made plain ones, and accents put together
    with their letter."""
    text = html.unescape(html.unescape(unicodedata.normalize("NFC", text).translate(_PLAIN)))
    return " ".join(text.replace("_", " ").translate(_NO_PUNCTUATION).lower().split())


class Words:
    """The model's own tokenizer: byte-pair merges over 256,000 pieces, read
    from the ``tokenizer.json`` that was downloaded with it."""

    PAD, END = 0, 1

    def __init__(self, path: Path) -> None:
        told = json.loads(path.read_text(encoding="utf-8"))
        model = told["model"]
        if model.get("type") != "BPE" or not model.get("byte_fallback"):
            raise Unsupported("a tokenizer of another kind")
        self.pieces: dict[str, int] = model["vocab"]
        #: Which two pieces join, the earliest in the file first.
        self.merges = {tuple(pair): rank for rank, pair in enumerate(model["merges"])}

    def cut(self, text: str) -> list[int]:
        """The numbers of the pieces *text* is made of."""
        parts = list(plain(text)[:LENGTH * 64].replace(" ", "\u2581"))
        while len(parts) > 1:
            ranks = [self.merges.get(pair, len(self.merges)) for pair in zip(parts, parts[1:])]
            best = min(ranks)
            if best == len(self.merges):
                break
            at = ranks.index(best)
            parts[at:at + 2] = [parts[at] + parts[at + 1]]
        found: list[int] = []
        for part in parts:
            if part in self.pieces:
                found.append(self.pieces[part])
            else:                                              # a letter it does not know, by its bytes
                found += [self.pieces[f"<0x{byte:02X}>"] for byte in part.encode("utf-8")]
        return found

    def __call__(self, texts: Sequence[str]) -> np.ndarray:
        """One row of :data:`LENGTH` numbers a sentence: its pieces, the end
        mark, and filler."""
        rows = np.full((len(texts), LENGTH), self.PAD, dtype="int64")
        for row, text in zip(rows, texts):
            found = [*self.cut(text)[:LENGTH - 1], self.END]
            row[:len(found)] = found
        return rows


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------

def _unit(rows: np.ndarray) -> np.ndarray:
    return (rows / np.linalg.norm(rows, axis=-1, keepdims=True)).astype("float32")


class SigLip:
    """Both halves of the model in *folder*. Raises when Core ML would not
    take what was made of it."""

    def __init__(self, folder: Path, *, gpu: bool = True) -> None:
        self.source = Path(folder) / WEIGHTS
        self.units = "gpu" if gpu else "cpu"
        self.words = Words(Path(folder) / TOKENIZER)
        tables = Tables(self.source)
        self.pieces = tables("text.token_embedding.weight")
        self.scale = float(np.exp(tables("logit_scale")[0]))
        self.bias = float(tables("logit_bias")[0])
        self.halves = {half: Half(self.source, half, units=self.units)
                       for half in ("picture", "sentence")}

    def _run(self, half: str, rows: np.ndarray) -> np.ndarray:
        out = []
        for at in range(0, len(rows), BATCH):
            part = rows[at:at + BATCH]
            # The last round is made up to a full one with its last row.
            given = np.concatenate([part, np.repeat(part[-1:], BATCH - len(part), axis=0)])
            out.append(self.halves[half].run({half: given})[0][:len(part)])
        if not out:
            return np.empty((0, WIDTH), dtype="float32")
        found = _unit(np.concatenate(out))
        if not np.isfinite(found).all():
            raise RuntimeError("Core ML's answer is not a vector")
        return found

    def pictures(self, rows: np.ndarray) -> np.ndarray:
        """A unit vector for each picture, prepared by :func:`prepared`."""
        return self._run("picture", rows)

    def sentences(self, texts: Sequence[str]) -> np.ndarray:
        """A unit vector for each sentence."""
        return self._run("sentence", np.asarray(self.pieces[self.words(texts)]))


def prepared(image: Any) -> np.ndarray:
    """A PIL picture as the model was trained to see it: the whole of it
    squeezed square, its colours from -1 to 1."""
    from PIL import Image                                      # noqa: PLC0415
    small = image.convert("RGB").resize((SIDE, SIDE), Image.Resampling.BICUBIC)
    values = np.asarray(small, dtype="float32").transpose(2, 0, 1) / np.float32(255)
    return (values - np.float32(0.5)) / np.float32(0.5)
