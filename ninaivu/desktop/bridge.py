"""What the Mac's own Control Panel window asks of Ninaivu, one JSON line at a time.

Ninaivu.app draws its window and its menu bar icon itself, in Swift
(installers/macos/panel/). Everything it shows and does is still decided
here, by the same :class:`~ninaivu.desktop.control.Controller` the Tk panel
uses, so the two cannot come to disagree about how Ninaivu is started or
stopped. The app starts this as its child:

    Ninaivu.app/Contents/MacOS/ninaivu-launcher --bridge [--open family | --tray | --quiet]

and reads one JSON object per line from its standard output:

* ``sample``: every reading, about once a second, with the state, the
  addresses and the progress card, worded and ready to show;
* ``done`` and ``error``: how an action asked for ended;
* ``log``: new lines of the log being followed;
* ``ask``: a question for the person; ``tell``: something to say in a dialog;
* ``open``: an address for the browser; ``show``: bring the window up;
* ``people``: who a password can be reset for;
* ``already``: another Ninaivu is open and has been told; ``quit``: close now.

It writes one JSON object per line to its standard input, ``{"do": ...}``
(:data:`Bridge.COMMANDS`). When the app goes, however it goes, that input
ends, and this ends as the Tk panel does when it is closed: Ninaivu keeps
running, a restart half-way is handed over, and the library being given back
to an older version is finished first.
"""
from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import logging
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import IO, Any, Callable

from . import autostart, control, instance, portable
from .control import Controller, Monitor
from .logs import LogTail
from .progress import describe_step, heading, may_stop, percent, remaining, stop_warning, stuck_words

log = logging.getLogger(__name__)

#: The operations that can be left to finish without this program.
KINDS = {"Starting": "starting", "Restarting": "restarting", "Stopping": "stopping"}
#: The logs the window can follow.
LOGS = {"server": "server.log", "ai": "ollama.log"}
#: The page addresses a click elsewhere on the Mac may ask for: a photograph
#: (Spotlight, a widget) or a search (Siri, Shortcuts).
PLACE = re.compile(r"#(photo-[0-9]{1,18}|search-[A-Za-z0-9%._~+-]{1,600})\Z")


class Card:
    """The progress card's words, for a start, a restart or a stop."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        self._clock, self._wall = clock, wall
        self.clear()

    def clear(self) -> None:
        self.step: str | None = None
        self._share: float | None = None
        self._began: tuple[float, float] | None = None
        self._moved: tuple[Any, float] = (None, 0.0)

    def words(self, kind: str, step: str, share: float | None, seconds: float | None,
              step_since: float | None = None) -> dict[str, Any]:
        now, wall = self._clock(), self._wall()
        if step != self.step or share is None or (self._share is not None and share < self._share):
            self._began = None if share is None else (now, share)
        self.step, self._share = step, share
        key = (step, None if share is None else round(share, 3))
        if key != self._moved[0]:
            self._moved = (key, wall)
        # A step with no figure is timed from when the server began it.
        quiet = wall - (step_since if share is None and step_since else self._moved[1])
        stuck = quiet > control.STALL_SECONDS
        title, detail = describe_step(step)
        return {"heading": heading(kind, seconds), "title": title, "detail": detail,
                "share": share, "figure": percent(share), "left": remaining(self._began, share, now),
                "warning": stuck_words(quiet) if stuck else "",
                "stoppable": kind in ("starting", "restarting") and may_stop(step, stuck)}


class Bridge:
    """The Controller, spoken to over two pipes."""

    COMMANDS = ("start", "stop", "restart", "open", "stop-start", "autostart", "trust", "people",
                "reset-password", "logs", "update", "go-back", "answer", "window")

    def __init__(self, out: IO[str], controller: Any = None, monitor: Any = None,
                 check_report: str | None = None) -> None:
        self._out, self._writing = out, threading.Lock()
        self.controller = controller or Controller()
        self.monitor = monitor or Monitor(self.controller)
        self.controller.on_progress = self._progress
        self.check_report = check_report
        self.finished = threading.Event()
        self._claim = threading.Lock()
        self.busy: str | None = None
        self._worker: threading.Thread | None = None
        self._card = Card()
        self._waiting: tuple[str, float | None, float | None] = ("starting", None, None)
        self._numbers = itertools.count(1)
        self._answers: dict[int, queue.Queue[bool]] = {}
        self._following: str | None = None
        self._log_changed = threading.Event()
        self._look = threading.Event()
        #: Whether the window is on the screen: the menu bar icon alone needs
        #: no reading every second.
        self.watched = True

    # -- saying things --------------------------------------------------------

    def say(self, event: str, **fields: Any) -> None:
        line = json.dumps({"event": event, **fields}, ensure_ascii=False)
        with self._writing:
            try:
                self._out.write(line + "\n")
                self._out.flush()
            except (OSError, ValueError):
                self.finished.set()                     # the app has gone

    def ask(self, title: str, question: str, yes: str = "OK") -> bool:
        """A question in the window. No answer (the app went) is a no."""
        number = next(self._numbers)
        answer: queue.Queue[bool] = queue.Queue()
        self._answers[number] = answer
        self.say("ask", id=number, title=title, text=question, yes=yes)
        try:
            while not self.finished.is_set():
                with contextlib.suppress(queue.Empty):
                    return answer.get(timeout=0.5)
            return False
        finally:
            self._answers.pop(number, None)

    def tell(self, title: str, text: str) -> None:
        self.say("tell", title=title, text=text)

    # -- the readings ---------------------------------------------------------

    def _progress(self, step: str, seconds: float, share: float | None) -> None:
        self._waiting = (step, seconds, share)

    def reading(self) -> dict[str, Any]:
        """Everything the window shows, in one object."""
        sample = self.monitor.sample()
        record = sample.pop("record", None)
        under_way = sample.pop("under_way", None)
        busy = self.busy
        if record and not busy:
            with contextlib.suppress(KeyError, TypeError, OSError):
                self.controller.capture_running_settings()
        card = None
        if busy:
            step, seconds, share = self._waiting
            state, status = "busy", busy
            card = self._card.words(KINDS.get(busy, busy), step, share, seconds)
        elif under_way:
            state, status = "busy", KINDS_SAID.get(under_way["kind"], "Starting")
            card = self._card.words(under_way["kind"], under_way["step"], under_way["progress"],
                                    max(0.0, time.time() - under_way["since"]),
                                    under_way.get("step_since"))
        else:
            self._card.clear()
            state = "running" if record else "stopped"
            status = "Running" if record else "Stopped"
        return {**sample, "state": state, "status": status, "own": bool(busy), "card": card,
                "family": self._address(False), "console": self._address(True),
                "https": self._own_certificate(record),
                "autostart": autostart.enabled(), "goBack": self._older() or ""}

    def _address(self, admin: bool) -> str:
        try:
            return self.controller.server_url(admin)
        except Exception:                               # noqa: BLE001 - a line of text
            return ""

    def _own_certificate(self, record: dict[str, Any] | None) -> bool:
        """Served over HTTPS with the certificate Ninaivu made itself."""
        arguments = self.controller.settings.get("arguments", [])
        custom = any(str(a) == "--cert" or str(a).startswith("--cert=") for a in arguments)
        return bool(record) and (record or {}).get("scheme") == "https" and not custom

    @staticmethod
    def _older() -> str | None:
        try:
            return portable.can_go_back()
        except Exception:                               # noqa: BLE001 - not offered, then
            return None

    def watch(self) -> None:
        """The readings, about once a second, until the app goes."""
        while not self.finished.is_set():
            try:
                self.say("sample", **self.reading())
            except Exception:                           # noqa: BLE001 - a reading, not the program
                log.exception("a reading failed")
            self._look.wait(1 if self.watched or self.busy else 5)
            self._look.clear()

    def follow(self) -> None:
        """The log the window shows, as it is written."""
        tail, following = None, None
        while not self.finished.is_set():
            wanted = self._following
            if wanted != following:
                following = wanted
                tail = LogTail(Path(self.controller.logs) / LOGS[wanted]) if wanted else None
                if wanted:
                    self.say("log", source=wanted, text="", fresh=True)
            if tail is not None:
                try:
                    text = tail.read()
                except OSError as exc:
                    text = f"[The log cannot be read: {exc}]\n"
                    tail, following = None, None
                    self._following = None
                if text:
                    self.say("log", source=wanted, text=text, fresh=False)
            self._log_changed.wait(0.7 if wanted else 3600)
            self._log_changed.clear()

    # -- doing things ---------------------------------------------------------

    def run(self, label: str, operation: Callable[[], str]) -> bool:
        """*operation* on a thread of its own, one at a time."""
        with self._claim:
            if self.busy:
                return False
            self.busy = label
        self._waiting = ("starting" if label == "Starting" else "finishing what is in hand", None, None)
        self._card.clear()

        def work() -> None:
            kind, answer = "done", ""
            try:
                answer = operation()
            except control.StartStopped as stopped:     # asked for: said, not alarmed
                answer = str(stopped)
            except Exception as error:                  # noqa: BLE001 - said in the window
                kind, answer = "error", str(error) or error.__class__.__name__
            self.busy = None
            self._look.set()
            self.say(kind, message=answer)
            if self.check_report:
                self._report(kind, answer)
            elif kind == "done" and self.controller.went_back:
                self.say("quit", message=answer)

        self._worker = threading.Thread(target=work, name="ninaivu-panel-action", daemon=True)
        self._worker.start()
        return True

    def start(self) -> None:
        self.run("Starting", self.controller.start)

    def start_on_open(self) -> None:
        """Opening Ninaivu starts it, unless it is running already."""
        if self.controller.record():
            if self.check_report:
                self._report("done", "Ninaivu is already running.")
        else:
            self.start()

    def restart(self) -> str:
        self.controller.stop()
        return self.controller.start()

    def open_page(self, page: str, place: str = "") -> None:
        """The family app or the console in the browser, Ninaivu started
        first when it is stopped."""
        place = place if PLACE.match(place) else ""
        admin = page == "console"

        def show() -> None:
            address = self.controller.local_url(admin)
            self.say("open", url=f"{address}/{place}" if place and not admin else address)

        if self.controller.record():
            show()
            return

        def start_then_show() -> str:
            message = self.controller.start()
            show()
            return message
        self.run("Starting", start_then_show)

    def stop_start(self) -> None:
        words = stop_warning(self._card.step)
        if self.ask("Stop Ninaivu starting?", words, yes="Stop This Start"):
            self.say("done", message=str(self.controller.stop_start()))

    def set_autostart(self, on: bool) -> None:
        self.say("done", message=autostart.enable(self.controller.root) if on else autostart.disable())

    def trust(self) -> None:
        """The certificate, by the same steps and questions as the Tk panel."""
        from .tray import Tray                          # noqa: PLC0415
        Tray(self.controller, run_async=False,
             notify=lambda _title, message: self.say("done", message=message),
             ask=lambda title, question: self.ask(title, question, yes="Trust"),
             open_url=lambda url: self.say("open", url=url)).trust_certificate()

    def people(self) -> None:
        from ..cli import reset_password as resetting   # noqa: PLC0415
        from ..server import auth                       # noqa: PLC0415
        conn = resetting.open_index()
        if conn is None:
            raise RuntimeError("Ninaivu is being updated. Try again in a minute.")
        try:
            found = auth.list_users(conn)
        finally:
            conn.close()
        if not found:
            self.tell("Reset a Password", "There is nobody yet. Open the console to create the administrator.")
            return
        self.say("people", names=[u.username for u in found if u.is_admin]
                 + [u.username for u in found if not u.is_admin])

    def reset_password(self, who: str, password: str) -> None:
        from ..cli import reset_password as resetting   # noqa: PLC0415
        conn = resetting.open_index()
        if conn is None:
            raise RuntimeError("Ninaivu is being updated. Try again in a minute.")
        try:
            name = resetting.reset(conn, who, password)
        except (LookupError, ValueError) as exc:
            self.say("password", problem=str(exc.args[0] if exc.args else exc))
            return
        finally:
            conn.close()
        self.say("password", problem="")
        self.tell("Password Changed", f"{name} can sign in with the new password.")

    def update(self) -> None:
        from .. import __version__                      # noqa: PLC0415
        folder = portable.this_folder()
        if folder is None:
            self.tell(f"Ninaivu {__version__}",
                      "This Ninaivu runs from its source folder:\n\n"
                      f"{self.controller.root}\n\nUpdate it there with git, then Restart. "
                      "Your photographs are never touched.")
            return
        self.tell(f"Ninaivu {__version__}", control.UPDATE_ADVICE.format(version=__version__))

    def go_back(self) -> None:
        version = self._older()
        if not version:
            return
        record = portable.brought_from() or {}
        if not self.ask(f"Go back to Ninaivu {version}?",
                        f"The library moves back to {record.get('folder')}. Ninaivu is stopped first. "
                        "Everything done in this version since (albums, names given to faces, people "
                        "added, settings) is not carried back; a copy of the library as it is now is "
                        "kept first, in backups/before-go-back. Your photographs are not touched.",
                        yes="Go Back"):
            return

        def operation() -> str:
            self.controller.stop()
            done = portable.go_back()
            self.controller.went_back = True
            return (f"The library is back with Ninaivu {done['version']}. "
                    f"Open Ninaivu from {done['folder']}.")
        self.run("Going back", operation)

    # -- being told -----------------------------------------------------------

    def told(self, request: dict[str, Any]) -> None:
        """One request from the app."""
        do = request.get("do")
        if do not in self.COMMANDS:
            return
        if do == "answer":
            waiting = self._answers.get(request.get("id", 0))
            if waiting is not None:
                waiting.put(bool(request.get("yes")))
        elif do == "window":
            self.watched = bool(request.get("on"))
            self._look.set()
        elif do == "logs":
            source = request.get("source")
            self._following = source if source in LOGS else None
            self._log_changed.set()
        elif do == "start":
            self.start()
        elif do == "stop":
            self.run("Stopping", self.controller.stop)
        elif do == "restart":
            self.run("Restarting", self.restart)
        else:
            work: dict[str, Callable[[], None]] = {
                "open": lambda: self.open_page(str(request.get("page")), str(request.get("place") or "")),
                "stop-start": self.stop_start,
                "autostart": lambda: self.set_autostart(bool(request.get("on"))),
                "trust": self.trust,
                "people": self.people,
                "reset-password": lambda: self.reset_password(str(request.get("who") or ""),
                                                              str(request.get("password") or "")),
                "update": self.update,
                "go-back": self.go_back,
            }
            # On a thread: some of these wait for an answer, which comes
            # through the very loop that is calling.
            threading.Thread(target=self._guarded, args=(work[str(do)],), daemon=True,
                             name=f"ninaivu-panel-{do}").start()

    def _guarded(self, work: Callable[[], None]) -> None:
        try:
            work()
        except Exception as error:                      # noqa: BLE001 - said in the window
            log.exception("the Control Panel could not do as asked")
            self.say("error", message=str(error) or error.__class__.__name__)

    def listen(self, lines: IO[str]) -> None:
        """Requests until the app goes."""
        for line in lines:
            try:
                request = json.loads(line)
            except ValueError:
                continue
            if isinstance(request, dict):
                self.told(request)

    def shown(self) -> bool:
        self.say("show")
        return True

    def close(self) -> None:
        """The app has gone. Ninaivu does not need it (Dashboard.close)."""
        self.finished.set()
        self._log_changed.set()
        self._look.set()
        busy, worker = self.busy, self._worker
        if busy == "Restarting" and getattr(self.controller, "started", None) is None:
            try:
                self.controller.hand_over_restart()
            except (OSError, ValueError, RuntimeError):
                log.exception("could not hand the restart over")
        if busy and busy not in KINDS and worker is not None:
            worker.join()                               # the library is being moved: finished first

    def _report(self, kind: str, answer: str) -> None:
        """For tools/check_portable.py, as the Tk panel writes it."""
        target = Path(self.check_report or "")
        partial = target.with_suffix(".tmp")
        partial.write_text(json.dumps({
            "title": "Ninaivu Control Panel", "kind": kind, "answer": answer,
            "running": bool(self.controller.record()), "tray": True, "tray_shown": True,
            "platform": sys.platform}), encoding="utf-8")
        os.replace(partial, target)
        self.say("quit", message=answer)


#: What a start or restart begun elsewhere is called while it is followed.
KINDS_SAID = {kind: label for label, kind in KINDS.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ninaivu.desktop.bridge")
    parser.add_argument("--tray", action="store_true", help="opened to the menu bar")
    parser.add_argument("--quiet", action="store_true",
                        help="opened by macOS for Siri or a widget: start nothing")
    parser.add_argument("--open", choices=("family", "console"))
    options, _ = parser.parse_known_args(argv)

    out = sys.stdout
    # Anything else printed here must not be read as an event.
    sys.stdout = sys.stderr
    portable.settle_quietly()
    portable.activate_environment()
    folder = control.control_dir(control.ninaivu_root())
    held: instance.Instance | None = None
    try:
        held = instance.claim(folder, say=options.open.encode("ascii") if options.open else instance.SHOW)
        if held is None:
            out.write('{"event": "already"}\n')
            out.flush()
            return 0
    except OSError:
        log.warning("could not tell whether Ninaivu is already open", exc_info=True)

    report = os.environ.get("NINAIVU_CHECK_OPEN", "").strip() or None
    try:
        bridge = Bridge(out, check_report=report)
    except (OSError, ValueError, portable.PortableError) as exc:
        out.write(json.dumps({"event": "failed", "message": str(exc)}) + "\n")
        out.flush()
        return 1
    if control.psutil is None:
        bridge.say("failed", message="The Control Panel needs psutil to see whether Ninaivu is running. "
                                     "Install requirements/requirements-desktop.txt into its environment.")
        return 1
    from .. import __version__                          # noqa: PLC0415
    bridge.say("hello", version=__version__, root=str(bridge.controller.root))
    if held is not None:
        held.serve(bridge.shown, bridge.open_page)
    threading.Thread(target=bridge.watch, name="ninaivu-panel-monitor", daemon=True).start()
    threading.Thread(target=bridge.follow, name="ninaivu-panel-logs", daemon=True).start()

    def begin() -> None:
        from .app import offer_the_older_library        # noqa: PLC0415
        if not report:
            offer_the_older_library(None, ask=lambda t, q: bridge.ask(t, q, yes="Bring It Across"),
                                    tell=bridge.tell, warn=bridge.tell)
        if options.open:
            bridge.open_page(options.open)
        elif not options.quiet:
            bridge.start_on_open()
        if not report and not options.quiet:
            from . import shortcuts                     # noqa: PLC0415
            shortcuts.settle_quietly(folder)

    threading.Thread(target=bridge._guarded, args=(begin,), daemon=True, name="ninaivu-panel-open").start()
    try:
        bridge.listen(sys.stdin)
    finally:
        bridge.close()
        if held is not None:
            held.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
