"""Small pictures along a video, on one sheet, for its seek bar.

Dragging along a long video, far from home above all, shows nothing until
the video itself has caught up. The viewer shows one of these instead, at
once. Up to a hundred moments are read, each by its own short ffmpeg that
jumps straight to it, so a three-hour film costs about what a clip does: a
second or so, the first time it is watched, and nothing after.
"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from . import media, upright

#: Shorter than this, the video itself is quick enough.
MIN_SECONDS = 10.0
MOST = 100
COLUMNS = 10
#: The longest side of one picture.
SIDE = 176
#: ffmpegs at once for one sheet, and sheets at once.
READERS = 8
_making = threading.BoundedSemaphore(2)
#: Sheets kept: 100 to 300 KB each.
KEPT = 1500


def frame_count(duration: float) -> int:
    """How many pictures a video *duration* seconds long has: one a second,
    up to :data:`MOST`. None for a short one."""
    return min(MOST, int(duration)) if duration >= MIN_SECONDS else 0


def _picture(source: Path, at: float) -> Image.Image | None:
    fit = f"scale={SIDE}:{SIDE}:force_original_aspect_ratio=decrease"
    try:
        out = subprocess.run(
            [str(media.FFMPEG), "-v", "error", "-nostdin", "-threads", "1",
             # The key frame before the moment is near enough, and far quicker.
             "-noaccurate_seek", "-ss", f"{at:.2f}", *media.LOCAL_ONLY, "-i", str(source),
             "-an", "-sn", "-dn", "-frames:v", "1", "-vf", fit,
             "-f", "image2pipe", "-c:v", "png", "-"],
            capture_output=True, timeout=20, check=False).stdout
        return Image.open(io.BytesIO(out)).convert("RGB") if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def make(source: Path, duration: float, target: Path, turn: int = 0) -> bool:
    """Write the sheet of *source* to *target*. False when too few of its
    moments could be read to be of use. *turn*: the index's own, clockwise."""
    count = frame_count(duration)
    if not count or not media.FFMPEG:
        return False
    with _making:
        if target.is_file():
            return True                       # made while this waited
        times = [duration * (n + 0.5) / count for n in range(count)]
        with ThreadPoolExecutor(READERS, thread_name_prefix="scrub") as readers:
            pictures = list(readers.map(lambda at: _picture(source, at), times))
        pictures = [p and upright.apply(p, turn) for p in pictures]
        read = [p for p in pictures if p is not None]
        if len(read) * 2 < count:
            return False
        width, height = read[0].size
        sheet = Image.new("RGB", (width * COLUMNS, height * -(-count // COLUMNS)))
        last = read[0]
        for n, picture in enumerate(pictures):
            last = picture or last            # one that would not read: the one before
            sheet.paste(last if last.size == (width, height) else last.resize((width, height)),
                        ((n % COLUMNS) * width, (n // COLUMNS) * height))
        target.parent.mkdir(parents=True, exist_ok=True)
        # Another name first: a sheet half written is never served.
        handle, part = tempfile.mkstemp(dir=target.parent, suffix=".part")
        try:
            with os.fdopen(handle, "wb") as out:
                sheet.save(out, "JPEG", quality=72, optimize=True)
            os.replace(part, target)
        except BaseException:
            Path(part).unlink(missing_ok=True)
            raise
        _keep_few(target.parent)
        return True


def _keep_few(folder: Path) -> None:
    files = []
    for path in folder.glob("*.jpg"):
        try:
            files.append((path.stat().st_mtime, path))
        except OSError:
            continue
    for _, old in sorted(files)[:max(0, len(files) - KEPT)]:
        old.unlink(missing_ok=True)
