"""Who and what stands in front in a photograph, for removing or blurring what
is behind them. Never sends photographs anywhere but this machine.

The mask is macOS's own (Vision's foreground mask, runtime/apple.py): there is
nothing to download, and it runs on the Neural Engine.
"""
from __future__ import annotations

import io
import threading

from PIL import Image

from ..runtime import apple

_MAX_PIXELS = 1600 * 1600

_slot = threading.BoundedSemaphore(1)


def available():
    """Whether background removal/blur can run right now."""
    return apple.wanted() and apple.can("mask")


def mask(image_bytes):
    """Return a single-channel PNG mask, same dimensions as the source, where white marks the foreground subject."""
    if not _slot.acquire(blocking=False):
        raise RuntimeError('Another background operation is running. Try again when it finishes.')
    try:
        with Image.open(io.BytesIO(image_bytes)) as source:
            if source.width * source.height > _MAX_PIXELS:
                raise ValueError('Use a photo preview up to 1600 pixels on a side.')
            image = source.convert('RGB')
        if not available():
            raise RuntimeError('This Mac cannot lift people out of photographs.')
        prepared = io.BytesIO()
        image.save(prepared, 'PNG', compress_level=1)
        found = apple.mask(prepared.getvalue())
        if found is None:
            raise RuntimeError('Vision could not read this photograph.')
        if not found:
            raise ValueError('Nobody stands out from this photograph.')
        with Image.open(io.BytesIO(found)) as answer:
            gray = answer.convert('L')
        if gray.size != image.size:
            gray = gray.resize(image.size, Image.Resampling.BILINEAR)
        output = io.BytesIO()
        gray.save(output, 'PNG')
        return output.getvalue()
    finally:
        _slot.release()
