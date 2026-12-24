"""A video played a quarter or a half turn round, without touching or copying it.

An MP4, a MOV and the like say which way up they go in 36 bytes of their
header: the track's display matrix. A phone writes it as it films, and every
browser follows it. A video that lost it (an old camera, an app that passed
it on) plays on its side. The Straighten pass, or somebody in the viewer,
decides its turn, which is kept in the index as a photograph's is; and the
bytes sent to the player are the file's own with those 36 changed on the way
out. Nothing is encoded, no second copy is kept, and the original is never
written to.
"""

from __future__ import annotations

import io
import math
import struct
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO, Iterator

#: What holds such a matrix. Anything else is played from a converted copy,
#: which is an MP4 (utils/proxies.py).
EXTS = frozenset({"mp4", "m4v", "mov", "3gp", "3g2"})

_ONE = 1 << 16
#: Clockwise turns, as the matrix's a, b, c, d.
_TURNS = {90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}


def needs_copy(row: dict[str, Any]) -> bool:
    """A turned video whose own file has nowhere to say so."""
    return (row.get("kind") == "video" and int(row.get("rotation") or 0) % 360 != 0
            and str(row.get("ext") or "").lower().lstrip(".") not in EXTS)


def _boxes(handle: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """``(type, body start, end)`` of each box between *start* and *end*."""
    at = start
    while at + 8 <= end:
        handle.seek(at)
        head = handle.read(16)
        if len(head) < 8:
            return
        size, kind, body = struct.unpack(">I", head[:4])[0], head[4:8], at + 8
        if size == 1 and len(head) == 16:
            size, body = struct.unpack(">Q", head[8:])[0], at + 16
        elif size == 0:
            size = end - at
        if size < body - at or at + size > end:
            return
        yield kind, body, at + size
        at += size


def _inside(handle: BinaryIO, start: int, end: int, wanted: bytes) -> tuple[int, int] | None:
    return next(((a, b) for kind, a, b in _boxes(handle, start, end) if kind == wanted), None)


@lru_cache(maxsize=512)
def _patches(path: str, size: int, mtime_ns: int, turn: int) -> tuple[tuple[int, bytes], ...]:
    """What to change, and where, for *path* to play *turn* further round."""
    out: list[tuple[int, bytes]] = []
    with open(path, "rb") as handle:
        moov = _inside(handle, 0, size, b"moov")
        if moov is None:
            return ()
        for kind, start, end in _boxes(handle, *moov):
            if kind != b"trak":
                continue
            mdia, tkhd = _inside(handle, start, end, b"mdia"), _inside(handle, start, end, b"tkhd")
            hdlr = _inside(handle, *mdia, b"hdlr") if mdia else None
            if hdlr is None or tkhd is None:
                continue
            handle.seek(hdlr[0] + 8)
            if handle.read(4) != b"vide":
                continue
            handle.seek(tkhd[0])
            # Version 1 keeps its times in 64 bits, 12 bytes more in all.
            at = tkhd[0] + (52 if handle.read(1) == b"\x01" else 40)
            if at + 44 > tkhd[1]:
                continue
            handle.seek(at)
            m = struct.unpack(">9i2I", handle.read(44))
            out.append((at, _turned(m, turn)))
    return tuple(out)


def _turned(m: tuple[int, ...], turn: int) -> bytes:
    a, b, c, d = m[0], m[1], m[3], m[4]
    ra, rb, rc, rd = _TURNS[turn]
    a, b, c, d = a * ra + b * rc, a * rb + b * rd, c * ra + d * rc, c * rb + d * rd
    # Turned about its corner, the picture leaves the screen: brought back.
    width, height = m[9] / _ONE, m[10] / _ONE
    xs = (0, a * width, c * height, a * width + c * height)
    ys = (0, b * width, d * height, b * width + d * height)
    return struct.pack(">9i", a, b, m[2], c, d, m[5], round(-min(xs)), round(-min(ys)), m[8])


def patches(path: str | Path, turn: int) -> tuple[tuple[int, bytes], ...]:
    """The changes that turn *path* by *turn* degrees clockwise; none when it
    is not such a file, or cannot be read."""
    turn = int(turn or 0) % 360
    if turn not in _TURNS:
        return ()
    try:
        stat = Path(path).stat()
        return _patches(str(path), stat.st_size, stat.st_mtime_ns, turn)
    except (OSError, struct.error):
        return ()


class TurnedFile(io.RawIOBase):
    """The file, read-only, with *changes* laid over its bytes."""

    def __init__(self, path: str | Path, changes: tuple[tuple[int, bytes], ...]) -> None:
        super().__init__()
        self._file = open(path, "rb")                     # noqa: SIM115 - closed by close()
        self._changes = changes

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._file.seek(offset, whence)

    def tell(self) -> int:
        return self._file.tell()

    def readinto(self, buffer: Any) -> int:
        at = self._file.tell()
        got = self._file.readinto(buffer)
        for start, data in self._changes:
            low, high = max(at, start), min(at + got, start + len(data))
            if low < high:
                buffer[low - at:high - at] = data[low - start:high - start]
        return got

    def close(self) -> None:
        self._file.close()
        super().close()


#: Where in a video the search looks: the middle first, then either side.
LOOKS = (0.5, 0.25, 0.75, 0.12, 0.88)
#: Looks that must agree, and that settle it when they find nothing to turn.
AGREE = 3
FIRST = 3


def judge(path: Path, duration: float, edge: int, rotation: int = 0) -> tuple[Any, Any, bool]:
    """``(a frame, the verdict, whether it is steady)`` for the search.

    One frame is not a video: the camera swings, somebody lies on a sofa. So
    a video is turned only when at least three of five moments across it say
    the same turn, near certainty each, and none as surely says another. As
    with a photograph, a direction the camera did write is never questioned.
    """
    from ..server import turn as turn_file                  # noqa: PLC0415
    from . import media, orientnet, upright                 # noqa: PLC0415

    votes: dict[int, list[tuple[float, Any]]] = {}
    shown = None
    asked_camera = False
    for n, part in enumerate(LOOKS):
        if n == FIRST and max((len(v) for t, v in votes.items() if t), default=0) < FIRST - 1:
            break
        frame = media.extract_video_frame(path, max(0.0, duration * part), max_side=edge)
        if frame is None:
            continue
        frame = upright.apply(frame, rotation)
        shown = shown or frame
        found, sure = orientnet.predict(frame)
        if sure < upright.MODEL_TAG1_CONFIDENCE:
            continue
        if found and not asked_camera:
            asked_camera = True
            if turn_file.video_rotation(path):
                return frame, upright.Verdict(), False
        votes.setdefault(found, []).append((sure, frame))
    if shown is None:
        raise OSError("no picture could be read from it")
    best = max(votes, key=lambda t: len(votes[t]), default=0)
    if not best or len(votes) > 1 or len(votes[best]) < AGREE:
        return shown, upright.Verdict(), False
    looks = votes[best]
    steady = sum(orientnet.agrees_all_ways(frame, best) for _, frame in looks[:AGREE]) >= AGREE - 1
    sure = math.floor(min(s for s, _ in looks) * 1000) / 1000
    return looks[0][1], upright.Verdict(best, "model", sure), steady
