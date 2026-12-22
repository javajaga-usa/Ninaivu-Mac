"""Photographing old prints with the iPhone, from the Mac.

Scan old prints takes a photograph of the prints. On a phone the page opens
the phone's camera; on the Mac there was only choosing a file. Continuity
Camera lets a Mac app open the iPhone's camera and be handed the picture, but
only an app: no web page can offer it. So Ninaivu opens a small window of its
own (``print_camera.swift``) on the Mac it runs on, asked for from a browser
on that same Mac, and takes in what the phone sent as if it had been chosen.

The pictures travel between the phone and the Mac, by macOS; nothing goes
through the internet. They are kept in a private folder under Ninaivu's state
directory until they are taken in, and one window is open at a time.

The window is compiled the first time it is wanted, like the helper for
Apple's AI (``apple.py``), so without the Mac's Swift compiler there is none,
and the page does not offer it.
"""
from __future__ import annotations

import logging
import secrets
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import apple

log = logging.getLogger(__name__)

SOURCE = Path(__file__).with_name("print_camera.swift")
#: Seconds a window may stay open: an album is slow work.
LONGEST = 3600.0
#: What the window writes, and nothing else, is read back.
SUFFIXES = {".heic", ".jpg", ".png", ".tiff"}

OPEN, DONE, CANCELLED = "open", "done", "cancelled"


@dataclass
class Window:
    id: str
    owner: int
    folder: Path
    proc: subprocess.Popen | None = None
    #: The window could not be opened at all.
    failed: bool = False
    opened: float = field(default_factory=time.monotonic)

    def state(self) -> str:
        if self.failed:
            return CANCELLED
        if self.proc is None:                       # still being compiled
            return OPEN
        code = self.proc.poll()
        if code is None:
            if time.monotonic() - self.opened < LONGEST:
                return OPEN
            self.proc.kill()
            return CANCELLED
        return DONE if code == 0 and self.photographs() else CANCELLED

    def photographs(self) -> list[Path]:
        return sorted(p for p in self.folder.iterdir()
                      if p.is_file() and not p.is_symlink() and p.suffix in SUFFIXES)


_lock = threading.Lock()
_window: Window | None = None


def available() -> bool:
    """Whether this computer can open the window: a Mac with the compiler, or
    with the window compiled already."""
    if sys.platform != "darwin":
        return False
    return apple.built(SOURCE).is_file() or bool(apple.compilers())


def _folder(state_dir: Path) -> Path:
    return Path(state_dir) / "print-camera"


def start(state_dir: Path, owner: int, most: int) -> str | None:
    """Open the window; its id, or None when one is open already."""
    global _window
    with _lock:
        if _window is not None:
            if _window.state() == OPEN:
                return None
            _discard(_window)
        home = _folder(state_dir)
        shutil.rmtree(home, ignore_errors=True)     # what a stopped Ninaivu left
        token = secrets.token_hex(16)
        folder = home / token
        folder.mkdir(parents=True, mode=0o700)
        _window = window = Window(token, owner, folder)
    # Compiling takes ten seconds the first time; the page asks after it.
    threading.Thread(target=_open, args=(window, most), daemon=True,
                     name="ninaivu-print-camera").start()
    return token


def _open(window: Window, most: int) -> None:
    program = apple.compiled(SOURCE)
    with _lock:
        if program is None or _window is not window:
            window.failed = True
            return
        try:
            window.proc = subprocess.Popen(
                [str(program), str(window.folder), str(int(most))],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            log.warning("could not open the window for the iPhone's camera: %s", exc)
            window.failed = True


def find(token: str, owner: int) -> Window | None:
    """The window with this id, for the person who opened it only."""
    window = _window
    return window if window is not None and window.id == token and window.owner == owner else None


def close(window: Window) -> None:
    """Done with it: the window closed if it is open, its pictures gone."""
    global _window
    with _lock:
        _discard(window)
        if _window is window:
            _window = None


def _discard(window: Window) -> None:
    window.failed = True
    if window.proc is not None and window.proc.poll() is None:
        window.proc.terminate()
        try:
            window.proc.wait(5)
        except subprocess.TimeoutExpired:
            window.proc.kill()
    shutil.rmtree(window.folder, ignore_errors=True)


def stop(*_: Any) -> None:
    """Ninaivu is stopping: nobody will take the pictures."""
    if _window is not None:
        close(_window)
