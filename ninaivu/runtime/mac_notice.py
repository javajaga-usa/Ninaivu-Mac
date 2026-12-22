"""A line in the Mac's own Notification Centre.

A failed backup or a failing drive should reach the person at the Mac without
their having set up a mail server first. So the notices ``utils/notify.py``
sends go here as well, unless ``notify_mac`` is turned off.

macOS shows a notice under the app that sent it. Ninaivu.app sends its own
(its executable's ``--notify`` mode, installers/macos/ninaivu_intents.swift),
with Ninaivu's name and icon, and a click opens Ninaivu; macOS asks once
whether it may. Without such an app (run from a checkout, or an older app),
or when the app may not, ``osascript`` shows the notice, under Script Editor's
name.
"""
from __future__ import annotations

import logging
import os
import plistlib
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)

#: The environment switch: "0" shows nothing (the tests set it).
SWITCH = "NINAIVU_MAC_NOTICES"

#: The Info.plist key of an app whose executable knows ``--notify``. An older
#: one would take the word for its launcher's, and open the Control Panel.
KNOWS = "NinaivuNotices"

#: Notification Centre shows a few lines; the console has the rest.
MOST = 400

_SCRIPT = ("on run argv", "display notification (item 2 of argv) with title (item 1 of argv)",
           "end run")


def available() -> bool:
    return (sys.platform == "darwin"
            and os.environ.get(SWITCH, "").strip().lower() not in ("0", "false", "no", "off"))


def _app() -> Path | None:
    """Ninaivu.app's executable, when it can show a notice itself."""
    from .spotlight import app_executable                       # noqa: PLC0415
    executable = app_executable()
    if executable is None:
        return None
    try:
        with (executable.parent.parent / "Info.plist").open("rb") as handle:
            return executable if plistlib.load(handle).get(KNOWS) else None
    except Exception:                                           # noqa: BLE001
        return None


def show(title: str, detail: str) -> str:
    """Show the notice: "ok", or why it was not shown. Never raises."""
    if not available():
        return "This computer shows no notifications."
    detail = detail if len(detail) <= MOST else detail[:MOST - 1].rstrip() + "…"
    commands = [["/usr/bin/osascript", *(part for line in _SCRIPT for part in ("-e", line)),
                 title, detail]]
    app = _app()
    if app is not None:
        commands.insert(0, [str(app), "--notify", title, detail])
    reason = ""
    for command in commands:
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=90, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            reason = str(exc)
            continue
        if done.returncode == 0:
            return "ok"
        reason = (done.stderr or done.stdout).strip()
    log.info("the Mac did not show a notification: %s", reason[:200])
    return "The Mac did not show the notification."
