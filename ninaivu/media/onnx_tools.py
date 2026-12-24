"""Local image tools on ONNX models: object removal, upscaling, face restoration, colourising.

Each runs on this machine with a model from :mod:`model_catalog`, using the
graphics card through DirectML where the model works there and the CPU where
it does not. Measured on an AMD Radeon 840M: Real-ESRGAN ×4 of a 256×320 image
1.0 s on DirectML against 12.4 s on the CPU; GFPGAN 0.34 s against 1.3 s. LaMa
fails on DirectML (an unsupported MatMul) and runs on the CPU in about 2 s.

Colourising runs on a DDColor ONNX file: the catalogue's ``colour`` entry
downloads it as ``ddcolor.onnx`` into the models folder's ``onnx``
subfolder, where a file placed by hand was always looked for; a different
file can still be named by ``NINAIVU_COLORIZE_MODEL`` (or the
``colorize_model`` setting). ``colorize_model_path`` says where it is looked
for. The viewer's Add colour runs the same arithmetic in the model host
(models/colour/runner.py).

On a Mac the four run through Core ML instead (runtime/coreml_program.py): the
same files, the same answers, on the graphics chip, and no ONNX Runtime, which
has no build for the Python this edition runs on. Measured on an M5 Max, once
loaded: 0.2 s an upscaling tile, under 0.1 s for each of the others; the first
use after a pause takes 2 to 8 s to load the model.

Nothing is downloaded here and no photograph leaves the machine.
"""
from __future__ import annotations

import io
import logging
import threading
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import model_catalog
from ..models.colour.files import COLORIZE_FILES, colorize_model_path  # noqa: F401 - the old names
from ..models.colour.lab import (COLORIZE_INPUT, MONO_SPREAD, MONO_TINT,  # noqa: F401
                                 colour_image, grey_of_lightness, lab_to_rgb,
                                 lightness, looks_black_and_white)
from .safe_image import open_untrusted

log = logging.getLogger(__name__)

#: Models known not to run on DirectML; they go straight to the CPU.
CPU_ONLY = {"lama"}
#: The longest input side accepted, and the upscale input cap (×4 → 8192 px).
MAX_INPUT_SIDE = 4096
MAX_UPSCALE_INPUT = 2048
#: Real-ESRGAN runs in tiles so a large photo fits in graphics memory.
TILE = 256
TILE_OVERLAP = 16

#: The Enhance tools the Playground offers, each with the model it runs on.
#: "colorize" is not named after its catalogue entry ("colour"), and may be a
#: file placed by hand, so its label lives here rather than in the catalogue.
ENHANCE_TOOLS = ("upscale", "restore", "colorize")
LABELS = {"colorize": "Colourise (DDColor)"}

_sessions: dict[str, Any] = {}
_lock = threading.Lock()
#: One inference per model at a time; sessions are thread-safe, memory is not.
_running = {model_id: threading.Lock() for model_id in ("lama", "upscale", "restore", "colorize")}


def _onnxruntime_present() -> bool:
    import importlib.util
    return importlib.util.find_spec("onnxruntime") is not None


def _core_ml() -> bool:
    from ..runtime import coreml_program                       # noqa: PLC0415
    return coreml_program.ready()


def available(model_id: str) -> bool:
    if model_id == "colorize":
        path = colorize_model_path()
        return bool(path and path.is_file()) and (_onnxruntime_present() or _core_ml())
    return model_catalog.installed(model_id) and not model_catalog.missing_packages(model_id)


def label(model_id: str) -> str:
    return LABELS.get(model_id) or str(model_catalog.MODELS[model_id]["label"])


def _model_path(model_id: str) -> str:
    if model_id == "colorize":
        return str(colorize_model_path())
    return str(model_catalog.file_path(model_catalog.MODELS[model_id]["files"][0]))


def _session(model_id: str, *, cpu: bool = False):
    import onnxruntime as ort

    key = f"{model_id}:{'cpu' if cpu else 'auto'}"
    with _lock:
        if key in _sessions:
            return _sessions[key]
        path = _model_path(model_id)
        options = ort.SessionOptions()
        providers = ["CPUExecutionProvider"]
        if not cpu and model_id not in CPU_ONLY and "DmlExecutionProvider" in ort.get_available_providers():
            # DirectML's documented requirements for a session.
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            providers = ["DmlExecutionProvider", "CPUExecutionProvider"]
        _sessions[key] = ort.InferenceSession(path, options, providers=providers)
        return _sessions[key]


def _run_core_ml(model_id: str, feeds: dict[str, np.ndarray]) -> np.ndarray:
    """Run once as a Core ML program, which is made for pictures of one size."""
    from ..runtime.coreml_program import Program               # noqa: PLC0415

    height = width = 0
    if model_id == "upscale":
        # A photograph narrower or lower than a tile: its last row and column
        # are repeated out to a whole one, and cut off after.
        tile = feeds["input"]
        height, width = tile.shape[2:]
        feeds = {"input": np.pad(tile, ((0, 0), (0, 0), (0, TILE - height), (0, TILE - width)),
                                 mode="edge")}
    path = _model_path(model_id)
    key = f"{model_id}:coreml:{path}"
    with _lock:
        program = _sessions.get(key)
    if program is None or not program.model.is_dir():
        program = Program(path, {name: values.shape for name, values in feeds.items()})
        with _lock:
            _sessions[key] = program
    answer = program.run(feeds)[0]
    return answer[:, :, :height * 4, :width * 4] if height else answer


def _run(model_id: str, feeds: dict[str, np.ndarray]) -> np.ndarray:
    """Run once, on the graphics card if possible, falling back to the CPU for good."""
    if not available(model_id):
        if model_id == "colorize":
            raise RuntimeError("The colourising model is not installed. An administrator can "
                               "download it in the console's AI models tab (Colour for "
                               "black-and-white photographs), or place a DDColor ONNX file "
                               "(ddcolor.onnx) in the AI models folder's onnx subfolder.")
        raise RuntimeError(f"The {label(model_id)} model is not installed. "
                           "An administrator can download it in the console's AI models tab.")
    with _running[model_id]:
        if _core_ml():
            try:
                return _run_core_ml(model_id, feeds)
            except Exception:                           # noqa: BLE001 - the other way, if it is here
                if not _onnxruntime_present():
                    raise
                log.warning("%s would not run on Core ML; using ONNX Runtime", model_id,
                            exc_info=True)
        session = _session(model_id)
        try:
            return session.run(None, feeds)[0]
        except Exception:                               # noqa: BLE001 - a provider failure
            if session.get_providers()[0] == "CPUExecutionProvider":
                raise
            # The graphics card could not run it; use the CPU from now on.
            cpu_session = _session(model_id, cpu=True)
            with _lock:
                _sessions[f"{model_id}:auto"] = cpu_session
            return cpu_session.run(None, feeds)[0]


def _open(data: bytes, limit: int = MAX_INPUT_SIDE) -> Image.Image:
    with Image.open(io.BytesIO(data)) as source:
        if max(source.size) > limit:
            raise ValueError(f"Use a photo up to {limit} pixels on a side.")
        return source.convert("RGB")


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


# ---------------------------------------------------------------------------

def remove(image_bytes: bytes, mask_bytes: bytes) -> bytes:
    """Fill the painted area with LaMa, working on a region around it.

    LaMa works at 512×512. Shrinking a whole photo to that loses detail
    everywhere, so the model sees a square around the painted area with
    context on every side, and only the painted pixels (with a soft edge)
    are written back into the full-size photo.
    """
    image = _open(image_bytes)
    with open_untrusted(mask_bytes, MAX_INPUT_SIDE * MAX_INPUT_SIDE) as source:
        painted = source.convert("L").resize(image.size, Image.Resampling.NEAREST)
    mask = painted.point(lambda value: 255 if value > 24 else 0)
    box = mask.getbbox()
    if not box:
        raise ValueError("Paint over the object to remove before applying.")

    left, top, right, bottom = box
    side = max(right - left, bottom - top) * 2 + 64
    side = min(max(side, 256), max(image.size))
    cx, cy = (left + right) // 2, (top + bottom) // 2
    x0 = max(0, min(cx - side // 2, image.width - side))
    y0 = max(0, min(cy - side // 2, image.height - side))
    region = (x0, y0, min(image.width, x0 + side), min(image.height, y0 + side))

    crop = image.crop(region).resize((512, 512), Image.Resampling.LANCZOS)
    crop_mask = mask.crop(region).resize((512, 512), Image.Resampling.NEAREST)
    pixels = np.asarray(crop, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
    holes = (np.asarray(crop_mask, dtype=np.float32) > 127).astype(np.float32)[None, None]
    output = _run("lama", {"image": pixels, "mask": holes})[0]
    filled = Image.fromarray(np.clip(output.transpose(1, 2, 0), 0, 255).astype(np.uint8))
    filled = filled.resize((region[2] - region[0], region[3] - region[1]), Image.Resampling.LANCZOS)

    blend = mask.crop(region).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(3))
    result = image.copy()
    result.paste(Image.composite(filled, image.crop(region), blend), region[:2])
    return _png(result)


# ---------------------------------------------------------------------------
# Upscaling
# ---------------------------------------------------------------------------

def upscale(image_bytes: bytes, on_progress=None) -> bytes:
    """Real-ESRGAN ×4, in overlapping tiles."""
    image = _open(image_bytes, MAX_UPSCALE_INPUT)
    pixels = np.asarray(image, dtype=np.float32) / 255.0
    height, width, _ = pixels.shape
    output = np.zeros((height * 4, width * 4, 3), dtype=np.float32)
    weight = np.zeros((height * 4, width * 4, 1), dtype=np.float32)
    step = TILE - TILE_OVERLAP
    starts_y = list(range(0, max(1, height - TILE_OVERLAP), step)) or [0]
    starts_x = list(range(0, max(1, width - TILE_OVERLAP), step)) or [0]
    # The last of a row or column starts further back rather than being a
    # sliver: whole tiles are all a Core ML program takes, and the model does
    # better seeing what is beside the edge.
    starts_y = [min(start, max(0, height - TILE)) for start in starts_y]
    starts_x = [min(start, max(0, width - TILE)) for start in starts_x]
    total, done = len(starts_y) * len(starts_x), 0
    for y in starts_y:
        for x in starts_x:
            tile = pixels[y:y + TILE, x:x + TILE]
            result = _run("upscale", {"input": tile.transpose(2, 0, 1)[None].copy()})[0]
            result = np.clip(result.transpose(1, 2, 0), 0, 1)
            th, tw = result.shape[:2]
            output[y * 4:y * 4 + th, x * 4:x * 4 + tw] += result
            weight[y * 4:y * 4 + th, x * 4:x * 4 + tw] += 1
            done += 1
            if on_progress:
                on_progress({"stage": "running", "value": done, "max": total})
    output /= np.maximum(weight, 1)
    return _png(Image.fromarray((output * 255 + 0.5).astype(np.uint8)))


# ---------------------------------------------------------------------------
# Face restoration
# ---------------------------------------------------------------------------

def _faces(image: Image.Image) -> list[tuple[int, int, int, int]]:
    """Face boxes, largest first, with near-duplicates from the two cascades merged."""
    from . import upright

    boxes = sorted(upright.find_faces(image, min_size=max(32, min(image.size) // 25)),
                   key=lambda b: b[2] * b[3], reverse=True)
    kept: list[tuple[int, int, int, int]] = []
    for x, y, w, h in boxes:
        cx, cy = x + w / 2, y + h / 2
        if any(abs(cx - (kx + kw / 2)) < kw / 2 and abs(cy - (ky + kh / 2)) < kh / 2
               for kx, ky, kw, kh in kept):
            continue
        kept.append((x, y, w, h))
    return kept[:12]


def restore(image_bytes: bytes, on_progress=None) -> bytes:
    """GFPGAN on each face found, blended back with a soft oval edge.

    Crops are generous squares around each detected face rather than aligned
    to facial landmarks, so strongly turned faces restore less well than
    front-on ones.
    """
    image = _open(image_bytes)
    faces = _faces(image)
    if not faces:
        raise ValueError("No faces were found in this photo.")
    result = image.copy()
    for index, (x, y, w, h) in enumerate(faces, start=1):
        side = int(max(w, h) * 1.9)
        cx, cy = x + w // 2, y + h // 2 - int(h * 0.08)
        region = (cx - side // 2, cy - side // 2, cx - side // 2 + side, cy - side // 2 + side)
        crop = result.crop(region).resize((512, 512), Image.Resampling.LANCZOS)
        pixels = (np.asarray(crop, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0 - 0.5) / 0.5
        output = _run("restore", {"input": pixels.astype(np.float32)})[0]
        restored = Image.fromarray(
            ((np.clip(output.transpose(1, 2, 0), -1, 1) + 1) * 127.5 + 0.5).astype(np.uint8))
        restored = restored.resize((side, side), Image.Resampling.LANCZOS)

        oval = Image.new("L", (side, side), 0)
        inset = side // 7
        ImageDraw.Draw(oval).ellipse((inset, inset, side - inset, side - inset), fill=255)
        oval = oval.filter(ImageFilter.GaussianBlur(side // 14))
        # Paste handles regions that run off the photo's edge.
        result.paste(Image.composite(restored, result.crop(region), oval), region[:2])
        if on_progress:
            on_progress({"stage": "running", "value": index, "max": len(faces)})
    return _png(result)


# ---------------------------------------------------------------------------
# Colourising
# ---------------------------------------------------------------------------

def colorize(image_bytes: bytes, on_progress=None) -> bytes:
    """DDColor on this process's own session: the Playground's Colourise.
    See :func:`colour_image`."""
    image = _open(image_bytes)
    return _png(colour_image(
        image, lambda grey: _run("colorize", {"input": grey}), on_progress=on_progress))


