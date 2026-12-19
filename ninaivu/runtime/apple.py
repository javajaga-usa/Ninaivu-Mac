"""Apple's own on-device AI, for the Spectrum edition's Mac.

macOS carries two things a photo library can use without downloading a
model: **Vision** (reading the words in a picture, and judging how well made
a picture is) and, on a Mac with Apple Intelligence, **the on-device language
model** of the Foundation Models framework, which looks at a picture and
writes about it. Both run on the Mac's own Neural Engine and graphics
processor; nothing leaves the machine.

Neither has a Python interface, so a small Swift program does the asking
(``apple_helper.swift``, beside this file). It is compiled here the first
time it is wanted, with the Swift compiler that comes with the Command Line
Tools, into the user's caches folder under a name taken from its source, so
an edited helper is compiled again and an unchanged one never is. It runs as
a helper process that reads one JSON request per line and answers each with
one JSON line.

Everything here is a best effort with a way back. Off a Mac, without the
Swift compiler, with Apple Intelligence turned off, or with
``NINAIVU_APPLE_AI=0``, :func:`can` answers False and each caller keeps the
model it always used (PP-OCR for text, sharpness for the best shot,
Florence-2 for descriptions). A helper that crashes or hangs costs one answer
and is started again for the next.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import select
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SOURCE = Path(__file__).with_name("apple_helper.swift")

#: The environment switch: "0" keeps Apple's AI out of this process.
SWITCH = "NINAIVU_APPLE_AI"

#: Seconds one answer may take before the helper is taken to be hung. Text
#: and looks are a fraction of a second; a description a second or two, and
#: longer the first time the model is loaded.
TIMEOUTS = {"hello": 30.0, "text": 60.0, "looks": 60.0, "describe": 180.0,
            "see": 60.0, "embed": 60.0, "picture": 60.0, "frame": 60.0, "plan": 60.0}

#: Seconds the Swift compiler may take. About ten on an M-series Mac.
COMPILE_SECONDS = 300.0

_lock = threading.Lock()
_helper: "_Helper | None" = None
_hello: dict[str, Any] | None = None
_broken: str | None = None


def wanted() -> bool:
    """Whether this process may use Apple's AI at all."""
    if sys.platform != "darwin":
        return False
    return os.environ.get(SWITCH, "").strip().lower() not in ("0", "false", "no", "off")


def _cache_dir() -> Path:
    told = os.environ.get("NINAIVU_APPLE_CACHE", "").strip()
    if told:
        return Path(told).expanduser()
    return Path.home() / "Library" / "Caches" / "Ninaivu" / "apple"


def _swiftc() -> str | None:
    found = shutil.which("swiftc")
    if found:
        return found
    xcrun = shutil.which("xcrun")
    if xcrun is None:
        return None
    try:
        done = subprocess.run([xcrun, "--find", "swiftc"], capture_output=True, text=True,
                              timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    path = done.stdout.strip()
    return path if done.returncode == 0 and path else None


def binary() -> Path | None:
    """The compiled helper, compiled now if it is not there yet; None when it
    cannot be (no compiler, or the source would not compile)."""
    try:
        source = SOURCE.read_bytes()
    except OSError:
        return None
    digest = hashlib.sha256(source).hexdigest()[:16]
    folder = _cache_dir() / digest
    target = folder / "ninaivu-apple"
    if target.is_file() and os.access(target, os.X_OK):
        return target
    compiler = _swiftc()
    if compiler is None:
        log.info("Apple's AI is not used: there is no Swift compiler "
                 "(xcode-select --install puts one here)")
        return None
    folder.mkdir(parents=True, exist_ok=True)
    # Several worker processes may want it at once: one compiles, the rest
    # wait on the lock file and then find it made.
    import fcntl                                             # noqa: PLC0415 - macOS only
    with open(folder / ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        if target.is_file() and os.access(target, os.X_OK):
            return target
        partial = folder / f"ninaivu-apple.{os.getpid()}.partial"
        try:
            done = subprocess.run(
                [compiler, "-O", "-parse-as-library", str(SOURCE), "-o", str(partial)],
                capture_output=True, text=True, timeout=COMPILE_SECONDS)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("could not compile the Apple AI helper: %s", exc)
            return None
        if done.returncode != 0 or not partial.is_file():
            log.warning("could not compile the Apple AI helper:\n%s", done.stderr[-2000:])
            partial.unlink(missing_ok=True)
            return None
        os.replace(partial, target)
    return target


class _Helper:
    """One helper process, asked one question at a time."""

    def __init__(self, path: Path) -> None:
        self.proc = subprocess.Popen(
            [str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, bufsize=0)
        self.lock = threading.Lock()
        self._buffer = b""

    def alive(self) -> bool:
        return self.proc.poll() is None

    def ask(self, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        with self.lock:
            assert self.proc.stdin is not None and self.proc.stdout is not None
            self.proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
            deadline = time.monotonic() + timeout
            fd = self.proc.stdout.fileno()
            while b"\n" not in self._buffer:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"no answer to {request.get('op')} in {timeout:.0f} s")
                ready, _, _ = select.select([fd], [], [], left)
                if not ready:
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise EOFError("the helper ended")
                self._buffer += chunk
            line, _, self._buffer = self._buffer.partition(b"\n")
            return json.loads(line.decode("utf-8"))

    def close(self) -> None:
        try:
            self.proc.kill()
            self.proc.wait(timeout=5)
        except Exception:                                    # noqa: BLE001
            pass


def _ask(op: str, **values: Any) -> dict[str, Any] | None:
    """One answer from the helper, or None when there is none to be had."""
    global _helper, _broken
    if not wanted():
        return None
    with _lock:
        if _broken is not None:
            return None
        if _helper is None or not _helper.alive():
            path = binary()
            if path is None:
                _broken = "no helper"
                return None
            try:
                _helper = _Helper(path)
            except OSError as exc:
                log.warning("could not start the Apple AI helper: %s", exc)
                _broken = str(exc)
                return None
        helper = _helper
    try:
        answer = helper.ask({"op": op, **values}, TIMEOUTS.get(op, 60.0))
    except (TimeoutError, EOFError, OSError, ValueError) as exc:
        log.warning("the Apple AI helper gave no answer to %s: %s", op, exc)
        helper.close()
        with _lock:
            if _helper is helper:
                _helper = None
        return None
    return answer if isinstance(answer, dict) else None


def hello() -> dict[str, Any]:
    """What Apple's AI can do on this Mac, asked once per process."""
    global _hello
    if _hello is None:
        _hello = _ask("hello") or {"ok": False}
    return _hello


def can(capability: str) -> bool:
    """Whether this Mac does *capability*: ``"text"``, ``"looks"`` and
    ``"see"`` (Vision), ``"embed"`` (Natural Language's sentence vectors),
    ``"picture"`` (Image I/O), ``"frame"`` (AVFoundation), ``"describe"`` and
    ``"plan"`` (the on-device language model)."""
    facts = hello()
    if not facts.get("ok"):
        return False
    if capability in ("text", "looks", "see"):
        return bool(facts.get("vision"))
    if capability in ("describe", "plan", "embed", "picture", "frame"):
        return bool(facts.get(capability))
    return False


def why_not_describe() -> str | None:
    """Why the on-device language model cannot describe pictures, or None."""
    facts = hello()
    if not facts.get("ok"):
        return "Apple's AI is not available in this process"
    if facts.get("describe"):
        return None
    return str(facts.get("describe_why_not") or "Apple Intelligence is not available")


def read_text(path: str | Path) -> list[tuple[str, float]] | None:
    """The lines of text Vision reads in a picture, each with its confidence;
    None when Vision gave no answer (the caller then uses its own reader)."""
    answer = _ask("text", path=str(path))
    if not answer or not answer.get("ok"):
        return None
    out = []
    for line in answer.get("lines") or []:
        try:
            out.append((str(line["text"]), float(line["score"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def looks(path: str | Path) -> float | None:
    """How well made a picture is, -1 to 1 (Vision's aesthetics score); a
    picture Vision takes for a receipt or screenshot counts low. None when
    Vision gave no answer."""
    answer = _ask("looks", path=str(path))
    if not answer or not answer.get("ok"):
        return None
    try:
        score = float(answer["score"])
    except (KeyError, TypeError, ValueError):
        return None
    if answer.get("utility"):
        score = min(score, -0.5)
    return max(-1.0, min(1.0, score))


def describe(path: str | Path) -> str | None:
    """One sentence about a picture from the on-device language model, or
    None when it gave none."""
    answer = _ask("describe", path=str(path))
    if not answer or not answer.get("ok"):
        if answer and answer.get("error"):
            log.info("the on-device model did not describe %s: %s", path, answer["error"])
        return None
    text = " ".join(str(answer.get("text") or "").split()).strip().strip('"')
    return text or None


def see(path: str | Path, *, limit: int = 12,
        floor: float = 0.1) -> list[tuple[str, float]] | None:
    """What Vision sees in a picture: its labels, best first, each with its
    confidence (at least *floor*); None when Vision gave no answer."""
    answer = _ask("see", path=str(path), limit=int(limit), floor=float(floor))
    if not answer or not answer.get("ok"):
        return None
    out = []
    for row in answer.get("labels") or []:
        try:
            out.append((str(row["label"]), float(row["score"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def embed(texts: list[str]) -> list[list[float]] | None:
    """A sentence vector for each of *texts* (Natural Language's English
    model, as it comes, not yet of unit length); None without an answer."""
    if not texts:
        return []
    answer = _ask("embed", texts=[str(text) for text in texts])
    if not answer or not answer.get("ok"):
        return None
    vectors = answer.get("vectors")
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        return None
    return vectors


def picture(path: str | Path, out: str | Path, *, edge: int) -> tuple[int, int] | None:
    """Write a copy of the photograph at *path* to *out* as a JPEG, no smaller
    than *edge* on its short side, keeping its metadata and leaving its
    orientation tag to be applied by the reader. Answers the photograph's own
    size, or None when Image I/O could not read it."""
    answer = _ask("picture", path=str(path), out=str(out), edge=int(edge))
    if not answer or not answer.get("ok"):
        return None
    try:
        return int(answer["width"]), int(answer["height"])
    except (KeyError, TypeError, ValueError):
        return None


def frame(path: str | Path, out: str | Path, *, at: float = 1.0,
          edge: int = 0) -> bool:
    """Write one frame of the video at *path*, near *at* seconds, to *out* as
    a JPEG, decoded by the Mac's media engine; at most *edge* pixels on its
    long side (0: full size). False when AVFoundation cannot play the file."""
    answer = _ask("frame", path=str(path), out=str(out), at=float(at), edge=int(edge))
    return bool(answer and answer.get("ok"))


def plan(system: str, user: str) -> dict[str, Any] | None:
    """The on-device model's reading of a search question, in the fields
    ``ask.question.PLAN_SCHEMA`` names; None without an answer."""
    answer = _ask("plan", system=str(system), user=str(user))
    if not answer or not answer.get("ok"):
        if answer and answer.get("error"):
            log.info("the on-device model did not read a question: %s", answer["error"])
        return None
    fields = answer.get("plan")
    return fields if isinstance(fields, dict) else None


def reset() -> None:
    """Forget the helper and what it said (tests, and a changed setting)."""
    global _helper, _hello, _broken
    with _lock:
        if _helper is not None:
            _helper.close()
        _helper, _hello, _broken = None, None, None
