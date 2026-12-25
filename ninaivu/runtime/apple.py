"""Apple's own on-device AI, for the Mac.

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
model it always used (PP-OCR for text, sharpness for the best shot), or
does without (descriptions, removing a background). A helper that crashes or hangs costs one answer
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
            "see": 60.0, "embed": 60.0, "picture": 60.0, "frame": 60.0,
            "frames": 180.0, "plan": 60.0, "faces": 120.0, "portraits": 60.0,
            "print": 60.0,
            "lift": 120.0, "mask": 120.0, "rectangles": 60.0, "listen": 900.0, "qr": 30.0,
            # A model is prepared for the Neural Engine the first time it is loaded.
            "net-compile": 180.0, "net": 180.0,
            # A gigabyte read and made ready for the graphics chip the first time.
            "program": 600.0}

#: Seconds the large Core ML programs stay loaded after the last one ran.
PROGRAM_IDLE = 600.0
#: The search model's (190 MB) stays as long as somebody may search again:
#: server/rest.py ends it when nobody has used Ninaivu for half an hour.
SEARCH_IDLE = 1800.0

#: Seconds the Swift compiler may take. About ten on an M-series Mac.
COMPILE_SECONDS = 300.0

_lock = threading.Lock()
_helper: "_Helper | None" = None
#: Further helper processes, so the scan's threads are not queued behind one
#: another for Vision: each process answers one question at a time, and the
#: Neural Engine and GPU have room for several. Measured on the Mac Studio.
_extra: list["_Helper"] = []
#: How many helper processes at most, and so how many photographs Vision
#: looks at side by side: one per three cores, from two to eight. Measured on
#: the Mac Studio (M5 Max, 18 cores) with the library's own 640 px previews:
#: one helper labelled and fingerprinted 64 a second, four 304, six 337, and
#: any more the same 337, because the Neural Engine is then the limit and not
#: the processor. Each helper is a small process (about 60 MB).
POOL = max(2, min(8, (os.cpu_count() or 4) // 3))


def parallel() -> int:
    """How many questions to Vision are worth asking at once: one per helper."""
    return max(1, POOL)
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


def compilers() -> list[str]:
    """The Swift compilers to try, best first.

    The ``swiftc`` on the PATH is the one the active developer directory
    names; when that is Xcode.app and its licence has not been agreed, it
    refuses to compile anything. The Command Line Tools' own compiler is not
    gated that way, so it is kept as a way back, told explicitly where its
    SDK is.
    """
    candidates: list[str] = []
    found = shutil.which("swiftc")
    if found:
        candidates.append(found)
    xcrun = shutil.which("xcrun")
    if xcrun is not None:
        try:
            done = subprocess.run([xcrun, "--find", "swiftc"], capture_output=True,
                                  text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            done = None
        if done is not None and done.returncode == 0:
            path = done.stdout.strip()
            if path and path not in candidates:
                candidates.append(path)
    tools = Path("/Library/Developer/CommandLineTools/usr/bin/swiftc")
    if tools.is_file() and str(tools) not in candidates:
        candidates.append(str(tools))
    return candidates


def _compiler_arguments(compiler: str) -> list[str]:
    """The compiler's own arguments: the Command Line Tools' compiler is told
    where its SDK is, so an unagreed Xcode licence cannot hide it."""
    arguments = [compiler, "-O", "-parse-as-library"]
    if "CommandLineTools" in compiler:
        sdk = Path(compiler).parents[2] / "SDKs" / "MacOSX.sdk"
        if sdk.is_dir():
            arguments += ["-sdk", str(sdk)]
    return arguments


def binary() -> Path | None:
    """The compiled helper; see :func:`compiled`."""
    return compiled(SOURCE, "ninaivu-apple")


def built(source: Path, name: str = "") -> Path:
    """Where *source* is, or would be, compiled to: one folder per version of
    it, so an update is compiled anew."""
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    return _cache_dir() / digest / (name or f"ninaivu-{source.stem.replace('_', '-')}")


def compiled(source: Path, name: str = "") -> Path | None:
    """The program in *source*, compiled now if it is not there yet; None when
    it cannot be (no compiler, or the source would not compile)."""
    try:
        target = built(source, name)
    except OSError:
        return None
    folder = target.parent
    if target.is_file() and os.access(target, os.X_OK):
        return target
    found = compilers()
    if not found:
        log.info("%s is not made: there is no Swift compiler "
                 "(xcode-select --install puts one here)", source.stem)
        return None
    folder.mkdir(parents=True, exist_ok=True)
    # Several worker processes may want it at once: one compiles, the rest
    # wait on the lock file and then find it made.
    import fcntl                                             # noqa: PLC0415 - macOS only
    with open(folder / ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        if target.is_file() and os.access(target, os.X_OK):
            return target
        partial = folder / f"{target.name}.{os.getpid()}.partial"
        errors: list[str] = []
        for compiler in found:
            try:
                done = subprocess.run(
                    _compiler_arguments(compiler) + [str(source), "-o", str(partial)],
                    capture_output=True, text=True, timeout=COMPILE_SECONDS)
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(f"{compiler}: {exc}")
                continue
            if done.returncode == 0 and partial.is_file():
                os.replace(partial, target)
                return target
            errors.append(f"{compiler}: {(done.stderr or '').strip()[-400:]}")
            partial.unlink(missing_ok=True)
        log.warning("could not compile %s:\n%s", source.name, "\n".join(errors[-2:]))
        return None


class _Helper:
    """One helper process, asked one question at a time."""

    def __init__(self, path: Path) -> None:
        self.proc = subprocess.Popen(
            [str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, bufsize=0)
        self.lock = threading.Lock()
        self._buffer = b""
        #: When it was last chosen for a question (:func:`_free_helper`).
        self.asked_at = time.monotonic()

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


def _free_helper() -> "_Helper":
    """A helper process not busy with another question, starting another
    (up to :data:`POOL`) when every one is; the first one otherwise. Called
    with ``_lock`` held, once the first helper is running."""
    assert _helper is not None
    for helper in (_helper, *_extra):
        if helper.alive() and not helper.lock.locked():
            helper.asked_at = time.monotonic()
            return helper
    _extra[:] = [helper for helper in _extra if helper.alive()]
    if 1 + len(_extra) < POOL:
        path = binary()
        if path is not None:
            try:
                started = _Helper(path)
                _extra.append(started)
                return started
            except OSError:
                pass
    _helper.asked_at = time.monotonic()
    return _helper


#: A helper asked nothing for this long is not in use.
HELPER_UNUSED = 60.0


def end_idle() -> None:
    """End the helpers nobody is using, and give their memory back; the next
    question starts one. One at work, or just chosen for a question, stays."""
    global _helper
    now = time.monotonic()

    def unused(helper: "_Helper") -> bool:
        return not helper.lock.locked() and now - helper.asked_at >= HELPER_UNUSED

    with _lock:
        ending = [helper for helper in _extra if unused(helper)]
        _extra[:] = [helper for helper in _extra if helper not in ending]
        if _helper is not None and unused(_helper):
            ending.append(_helper)
            _helper = _extra.pop(0) if _extra else None
    for helper in ending:
        helper.close()
    for programs in _programs.values():
        programs.end_unused()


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
        helper = _free_helper()
    try:
        answer = helper.ask({"op": op, **values}, TIMEOUTS.get(op, 60.0))
    except (TimeoutError, EOFError, OSError, ValueError) as exc:
        log.warning("the Apple AI helper gave no answer to %s: %s", op, exc)
        helper.close()
        with _lock:
            if _helper is helper:
                _helper = None
            elif helper in _extra:
                _extra.remove(helper)
        return None
    return answer if isinstance(answer, dict) else None


def hello() -> dict[str, Any]:
    """What Apple's AI can do on this Mac, asked once per process."""
    global _hello
    if _hello is None:
        _hello = _ask("hello") or {"ok": False}
    return _hello


def can(capability: str) -> bool:
    """Whether this Mac does *capability*: ``"text"``, ``"looks"``, ``"see"``,
    ``"faces"``, ``"portraits"`` and ``"prints"`` (Vision), ``"embed"`` (Natural Language's
    sentence vectors), ``"picture"`` (Image I/O), ``"hdr"`` (Core Image), ``"frame"``
    (AVFoundation), ``"describe"`` and ``"plan"`` (the on-device language
    model)."""
    facts = hello()
    if not facts.get("ok"):
        return False
    if capability in ("text", "looks", "see"):
        return bool(facts.get("vision"))
    if capability in ("describe", "plan", "embed", "picture", "hdr", "frame",
                      "faces", "portraits", "prints", "lift", "mask", "rectangles", "listen", "qr",
                      "net"):
        return bool(facts.get(capability))
    return False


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


def see(path: str | Path | None = None, *, png: bytes | None = None,
        limit: int = 12, floor: float = 0.1) -> list[tuple[str, float]] | None:
    """What Vision sees in a picture: its labels, best first, each with its
    confidence (at least *floor*); None when Vision gave no answer. *path* is
    the photograph's own file, or *png* its pixels as a PNG made in memory."""
    request: dict[str, Any] = {"limit": int(limit), "floor": float(floor)}
    if path is not None:
        request["path"] = str(path)
    elif png is not None:
        import base64                                          # noqa: PLC0415
        request["b64"] = base64.b64encode(png).decode("ascii")
    else:
        return None
    answer = _ask("see", **request)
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


def hdr(path: str | Path, out: str | Path, *, edge: int) -> bool:
    """Write a viewing copy of the HDR photograph at *path* to *out*: a JPEG,
    at most *edge* pixels on its long side, upright, without metadata, whose
    gain map carries the bright highlights. False, with nothing to use at
    *out*, for a photograph that is not HDR or could not be read."""
    answer = _ask("hdr", path=str(path), out=str(out), edge=int(edge))
    return bool(answer and answer.get("ok") and answer.get("hdr"))


def frame(path: str | Path, out: str | Path, *, at: float = 1.0,
          edge: int = 0) -> bool:
    """Write one frame of the video at *path*, near *at* seconds, to *out* as
    a JPEG, decoded by the Mac's media engine; at most *edge* pixels on its
    long side (0: full size). False when AVFoundation cannot play the file."""
    answer = _ask("frame", path=str(path), out=str(out), at=float(at), edge=int(edge))
    return bool(answer and answer.get("ok"))


def frames(path: str | Path, ats: list[float], out_dir: str | Path, *,
           edge: int = 0) -> list[dict[str, Any]] | None:
    """Several frames of one video in a single media-engine pass: the moments
    a clip is read by, at once, each written as *out_dir*/*index*.jpg. Each
    answer row says its width, height and the time it was reached; None when
    AVFoundation cannot play the file."""
    answer = _ask("frames", path=str(path), ats=[float(at) for at in ats],
                  out=str(out_dir), edge=int(edge))
    if not answer or not answer.get("ok"):
        return None
    rows = answer.get("frames")
    return rows if isinstance(rows, list) else None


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


def faceprints(path: str | Path | None = None, *, png: bytes | None = None) -> list[dict[str, Any]] | None:
    """Every face Vision finds in a photograph: its box and five points in
    whole pixels from the top left, its identity fingerprint as bytes, and its
    aligned crop as PNG bytes. *path* is the photograph's own file, or *png*
    its pixels as a PNG made in memory. None when Vision gave no answer."""
    request: dict[str, Any] = {"op": "faces"}
    if path is not None:
        request["path"] = str(path)
    elif png is not None:
        import base64                                          # noqa: PLC0415
        request["b64"] = base64.b64encode(png).decode("ascii")
    else:
        return None
    answer = _ask("faces", **{k: v for k, v in request.items() if k != "op"})
    if not answer or not answer.get("ok"):
        return None
    import base64                                                # noqa: PLC0415
    out: list[dict[str, Any]] = []
    for row in answer.get("faces") or []:
        try:
            face: dict[str, Any] = {
                "bbox": [float(value) for value in row["bbox"]],
                "landmarks": [[float(p[0]), float(p[1])] for p in row.get("landmarks") or []],
                "confidence": float(row.get("confidence") or 0.0),
            }
            if row.get("print"):
                face["print"] = base64.b64decode(str(row["print"]))
                face["print_count"] = int(row.get("print_count") or 0)
            if row.get("crop_png"):
                face["crop_png"] = base64.b64decode(str(row["crop_png"]))
            out.append(face)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def portraits(picture: bytes, boxes: list[list[float]]) -> list[float | None] | None:
    """How good a portrait of its person each face is, 0 to 1, by Vision's
    face capture quality: lighting, sharpness, expression, eyes and pose.
    *picture* is a JPEG or PNG in memory and *boxes* the faces in it, x, y,
    width and height in its pixels. None for a face Vision would not judge;
    None for them all when it gave no answer."""
    import base64                                                # noqa: PLC0415
    answer = _ask("portraits", b64=base64.b64encode(picture).decode("ascii"),
                  boxes=[[float(value) for value in box] for box in boxes])
    scores = answer.get("scores") if answer and answer.get("ok") else None
    if not isinstance(scores, list) or len(scores) != len(boxes):
        return None
    return [float(score) if isinstance(score, (int, float)) and 0 <= score <= 1 else None
            for score in scores]


def fingerprint(path: str | Path | None = None, *, png: bytes | None = None) -> bytes | None:
    """A photograph's own fingerprint (Vision's image feature print) as raw
    bytes: two pictures of the same thing sit close together on it, and two
    different things far apart. None when Vision gave no answer."""
    request: dict[str, Any] = {"op": "print"}
    if path is not None:
        request["path"] = str(path)
    elif png is not None:
        import base64                                          # noqa: PLC0415
        request["b64"] = base64.b64encode(png).decode("ascii")
    else:
        return None
    answer = _ask("print", **{k: v for k, v in request.items() if k != "op"})
    if not answer or not answer.get("ok"):
        return None
    import base64                                                # noqa: PLC0415
    try:
        return base64.b64decode(str(answer["print"]))
    except (KeyError, TypeError, ValueError):
        return None


def lift(path: str | Path, out: str | Path) -> bool | None:
    """The people and things in front of *path* lifted onto transparency,
    written as a PNG at *out*. True when something was lifted, False when
    Vision found nothing in front, None when Vision gave no answer."""
    answer = _ask("lift", path=str(path), out=str(out))
    if not answer or not answer.get("ok"):
        return None
    return bool(answer.get("found"))


def mask(png: bytes) -> bytes | None:
    """The people and things in front of a picture (its PNG or JPEG bytes) as
    a mask of the same size, white where they are: PNG bytes. Empty when
    Vision found nothing in front, None when it gave no answer."""
    import base64                                              # noqa: PLC0415
    answer = _ask("mask", b64=base64.b64encode(png).decode("ascii"))
    if not answer or not answer.get("ok"):
        return None
    if not answer.get("found"):
        return b""
    try:
        return base64.b64decode(str(answer["png"]), validate=True)
    except (KeyError, ValueError):
        return None


def rectangles(png: bytes) -> list[list[tuple[float, float]]] | None:
    """The rectangles Vision finds in a picture (its PNG or JPEG bytes): each
    four corners in whole pixels from the top left, clockwise from the
    top-left one, most certain first. None when Vision gave no answer."""
    import base64                                              # noqa: PLC0415
    answer = _ask("rectangles", b64=base64.b64encode(png).decode("ascii"))
    if not answer or not answer.get("ok"):
        return None
    out: list[list[tuple[float, float]]] = []
    for row in answer.get("rectangles") or []:
        try:
            out.append([(float(x), float(y)) for x, y in row["corners"]])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def listen(path: str | Path) -> dict[str, Any] | None:
    """What was said in the WAV at *path*, by Apple's on-device speech
    transcriber: ``{"text", "segments": [{"start", "end", "text"}]}``. None
    when it gave no answer."""
    answer = _ask("listen", path=str(path))
    if not answer or not answer.get("ok"):
        return None
    return {"text": str(answer.get("text") or ""),
            "segments": [dict(s) for s in answer.get("segments") or [] if isinstance(s, dict)]}


def qr(text: str, out: str | Path) -> bool:
    """*text* as a QR code, written as a PNG at *out*."""
    answer = _ask("qr", text=str(text), out=str(out))
    return bool(answer and answer.get("ok"))


def compile_net(source: str | Path, out: str | Path) -> None:
    """The Core ML model file at *source* compiled for this Mac, as the
    folder *out*. Raises ``RuntimeError`` with Core ML's reason."""
    answer = _ask("net-compile", path=str(source), out=str(out))
    if not answer or not answer.get("ok"):
        raise RuntimeError(str((answer or {}).get("error") or "Core ML gave no answer"))


def run_net(model: str | Path, b64: str, shape: tuple[int, ...], *, scale: float,
            bias: float, units: str = "all") -> dict[str, tuple[bytes, list[int]]]:
    """One picture (whole bytes, base64) through a compiled Core ML model:
    each output's 32-bit floats and shape, by name. Raises ``RuntimeError``."""
    import base64                                              # noqa: PLC0415
    answer = _ask("net", path=str(model), b64=b64, shape=[int(n) for n in shape],
                  scale=float(scale), bias=float(bias), units=units)
    if not answer or not answer.get("ok"):
        raise RuntimeError(str((answer or {}).get("error") or "Core ML gave no answer"))
    return {name: (base64.b64decode(row["b64"]), [int(n) for n in row["shape"]])
            for name, row in answer["outputs"].items()}


class _Programs:
    """A helper process for large Core ML programs (runtime/coreml_program.py).

    Together they hold gigabytes, so it is ended when nobody has used one for
    a while, and the memory goes back; and a picture being restored for
    seconds does not keep a question to Vision waiting.
    """

    def __init__(self, stay: float = PROGRAM_IDLE) -> None:
        self.lock = threading.Lock()
        self.stay = stay
        self.helper: "_Helper | None" = None
        self.idle: "threading.Timer | None" = None

    def end(self, idle: "threading.Timer | None" = None) -> None:
        with self.lock:
            if idle is not None and idle is not self.idle:
                return                                      # used again meanwhile
            self._end()

    def _end(self) -> None:
        """With the lock held."""
        if self.idle is not None:
            self.idle.cancel()
        if self.helper is not None:
            self.helper.close()
        self.helper = self.idle = None

    def end_unused(self) -> None:
        """End it now, unless it is at work."""
        if self.lock.acquire(blocking=False):
            try:
                self._end()
            finally:
                self.lock.release()

    def ask(self, path: Path, request: dict[str, Any]) -> dict[str, Any]:
        """One answer, with the lock held by the caller."""
        if self.idle is not None:
            self.idle.cancel()
            self.idle = None
        if self.helper is None or not self.helper.alive():
            self.helper = _Helper(path)
        try:
            answer = self.helper.ask(request, TIMEOUTS["program"])
        except (TimeoutError, EOFError, OSError, ValueError) as exc:
            self.helper.close()
            self.helper = None
            raise RuntimeError(f"Core ML gave no answer: {exc}") from exc
        self.idle = timer = threading.Timer(self.stay, lambda: self.end(timer))
        timer.daemon = True
        timer.start()
        return answer


#: One for the pictures being repaired and one for search, so that a search
#: does not wait for a picture that takes seconds.
_programs = {"pictures": _Programs(), "search": _Programs(SEARCH_IDLE)}


def end_programs() -> None:
    """Unload the large Core ML programs now, once any running one is done."""
    for programs in _programs.values():
        programs.end()


def run_program(model: str | Path, given: dict[str, tuple[bytes, tuple[int, ...]]], *,
                units: str = "gpu", keep: str = "pictures") -> dict[str, tuple[bytes, list[int]]]:
    """A compiled Core ML program run on 32-bit floats: each input's bytes
    and shape by name, and each output's. *keep* names the helper that keeps
    it loaded. Raises ``RuntimeError``."""
    import tempfile                                            # noqa: PLC0415
    if not wanted() or (path := binary()) is None:
        raise RuntimeError("Core ML is not available in this process")
    programs = _programs[keep]
    # The pictures pass through files only this user can read, gone at once.
    with programs.lock, tempfile.TemporaryDirectory(prefix="ninaivu-program-") as folder:
        inputs = {}
        for name, (data, shape) in given.items():
            place = Path(folder) / f"{name}.in"
            place.write_bytes(data)
            inputs[name] = {"path": str(place), "shape": [int(n) for n in shape]}
        answer = programs.ask(path, {"op": "program", "path": str(model), "inputs": inputs,
                                     "out": folder, "units": units})
        if not answer.get("ok"):
            raise RuntimeError(str(answer.get("error") or "Core ML gave no answer"))
        return {name: ((Path(folder) / f"{name}.f32").read_bytes(), [int(n) for n in shape])
                for name, shape in answer["outputs"].items()}


def reset() -> None:
    """Forget the helper and what it said (tests, and a changed setting)."""
    end_programs()
    global _helper, _hello, _broken
    with _lock:
        if _helper is not None:
            _helper.close()
        for helper in _extra:
            helper.close()
        _extra.clear()
        _helper, _hello, _broken = None, None, None
