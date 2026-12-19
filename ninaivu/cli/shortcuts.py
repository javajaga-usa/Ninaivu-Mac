"""Shortcuts for Siri on an iPhone, an iPad or another Mac.

``ninaivu shortcuts`` writes four Shortcuts into a folder, ready to AirDrop
or open on the device that should have them:

* **Spectrum memories** opens the family app on this day in past years.
* **Search Spectrum** asks what to look for and opens the family app on it.
* **Spectrum backup** makes one backup now.
* **Ask Spectrum** asks a question about the photographs and reads the
  answer out.

Each is said to Siri by its name. The first two only open the family app's
address, so they need nothing but the app and a person signed in to it. The
last two talk to the console (intents_api.py) and carry a **Shortcut key**:
a new key is made every time this runs, and the Shortcuts made before stop
working. The key counts only from the home network or Tailscale.

The Shortcuts are signed with ``shortcuts sign`` when this Mac can sign them,
so they open on another device without the "untrusted Shortcut" setting; a
copy that could not be signed is written unsigned, and says so.

The Mac Studio has to be on and Spectrum running for any of them to answer.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from . import use_utf8_output

#: Where the family app and the console answer on the home network, by the
#: names Spectrum gives itself over Bonjour.
FAMILY_URL = "http://ninaivu.local"
CONSOLE_URL = "http://ninaivu-admin.local:3000"

#: The placeholder Shortcuts writes where a variable sits inside a text.
GAP = "\ufffc"


def _text(*parts: Any) -> dict[str, Any]:
    """A Shortcuts text field: plain strings, and the outputs of earlier
    actions (``(uuid, name)``) dropped in where they stand."""
    string, attached = "", {}
    for part in parts:
        if isinstance(part, tuple):
            attached[f"{{{len(string)}, 1}}"] = {
                "OutputUUID": part[0], "OutputName": part[1], "Type": "ActionOutput"}
            string += GAP
        else:
            string += str(part)
    return {"Value": {"string": string, "attachmentsByRange": attached},
            "WFSerializationType": "WFTextTokenString"}


def _action(identifier: str, **parameters: Any) -> dict[str, Any]:
    return {"WFWorkflowActionIdentifier": f"is.workflow.actions.{identifier}",
            "WFWorkflowActionParameters": parameters}


def _fields(**pairs: Any) -> dict[str, Any]:
    """A dictionary field, for a request's headers or its JSON body."""
    items = [{"WFItemType": 0, "WFKey": _text(key),
              "WFValue": value if isinstance(value, dict) else _text(value)}
             for key, value in pairs.items()]
    return {"Value": {"WFDictionaryFieldValueItems": items},
            "WFSerializationType": "WFDictionaryFieldValue"}


def _workflow(actions: list[dict[str, Any]], *, colour: int, glyph: int) -> dict[str, Any]:
    return {
        "WFWorkflowClientVersion": "2607.0.4",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": colour,
                           "WFWorkflowIconGlyphNumber": glyph},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowTypes": [],
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowActions": actions,
    }


def _post(url: str, key: str, uid: str, **body: Any) -> dict[str, Any]:
    """Get Contents of URL, as a JSON POST with the Shortcut key."""
    parameters: dict[str, Any] = {
        "UUID": uid, "WFURL": url, "WFHTTPMethod": "POST",
        "ShowHeaders": True, "WFHTTPHeaders": _fields(**{"X-Ninaivu-Shortcut-Key": key}),
        "WFHTTPBodyType": "JSON",
    }
    if body:
        parameters["WFJSONValues"] = _fields(**body)
    return _action("downloadurl", **parameters)


def build(family_url: str, console_url: str, key: str) -> dict[str, dict[str, Any]]:
    """The four Shortcuts, by name, as Shortcuts' own property lists."""
    family_url = family_url.rstrip("/")
    console_url = console_url.rstrip("/")
    asked, coded, made, answer = (str(uuid.uuid4()).upper() for _ in range(4))
    question, sent, value = (str(uuid.uuid4()).upper() for _ in range(3))
    return {
        "Spectrum memories": _workflow([
            _action("url", WFURLActionURL=f"{family_url}/#memories"),
            _action("openurl"),
        ], colour=4282601983, glyph=59511),
        "Search Spectrum": _workflow([
            _action("ask", UUID=asked, WFAskActionPrompt="What should I look for?"),
            _action("urlencode", UUID=coded,
                    WFInput=_text((asked, "Provided Input"))),
            _action("url", UUID=made,
                    WFURLActionURL=_text(f"{family_url}/?q=", (coded, "URL Encoded Text"))),
            _action("openurl", WFInput=_text((made, "URL"))),
        ], colour=4282601983, glyph=59446),
        "Spectrum backup": _workflow([
            _post(f"{console_url}/api/admin/intents/backup", key, answer),
            _action("notification", WFNotificationActionTitle="Spectrum",
                    WFNotificationActionBody="Spectrum is making a backup now."),
        ], colour=463140863, glyph=61440),
        "Ask Spectrum": _workflow([
            _action("ask", UUID=question, WFAskActionPrompt="What would you like to know?"),
            _post(f"{console_url}/api/admin/intents/ask", key, sent,
                  question=_text((question, "Provided Input"))),
            _action("getvalueforkey", UUID=value, WFDictionaryKey="text",
                    WFInput=_text((sent, "Contents of URL"))),
            _action("showresult", Text=_text("Spectrum: ", (value, "Dictionary Value"))),
        ], colour=4282601983, glyph=59772),
    }


def _sign(unsigned: Path, signed: Path) -> bool:
    tool = shutil.which("shortcuts")
    if tool is None:
        return False
    try:
        done = subprocess.run([tool, "sign", "--mode", "anyone", "--input", str(unsigned),
                               "--output", str(signed)], capture_output=True, text=True,
                              timeout=120, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and signed.is_file() and signed.stat().st_size > 0


def write(folder: Path, family_url: str, console_url: str, key: str) -> list[tuple[Path, bool]]:
    """Write the Shortcuts into *folder*; each with whether it was signed."""
    folder.mkdir(parents=True, exist_ok=True)
    out: list[tuple[Path, bool]] = []
    workflows = build(family_url, console_url, key)
    with tempfile.TemporaryDirectory(prefix="ninaivu-shortcuts-") as scratch:
        for name, workflow in workflows.items():
            unsigned = Path(scratch) / f"{name}.shortcut"
            unsigned.write_bytes(plistlib.dumps(workflow, fmt=plistlib.FMT_BINARY))
            target = folder / f"{name}.shortcut"
            signed = _sign(unsigned, target)
            if not signed:
                shutil.copyfile(unsigned, target)
            os.chmod(target, 0o600)
            out.append((target, signed))
    return out


def main(argv: list[str] | None = None) -> int:
    use_utf8_output()
    parser = argparse.ArgumentParser(
        prog="ninaivu shortcuts",
        description="Write Siri Shortcuts for an iPhone, an iPad or another Mac. "
                    "Making them again makes a new key; the Shortcuts made before stop working.")
    parser.add_argument("folder", nargs="?", default=str(Path.home() / "Desktop" / "Spectrum Shortcuts"),
                        help="where to write them (default: a folder on the Desktop)")
    parser.add_argument("--family-url", default=FAMILY_URL,
                        help=f"the family app's address (default {FAMILY_URL})")
    parser.add_argument("--console-url", default=CONSOLE_URL,
                        help=f"the console's address (default {CONSOLE_URL})")
    args = parser.parse_args(argv)

    from ..api.intents_api import make_key                     # noqa: PLC0415
    from ..server.config import Config                         # noqa: PLC0415
    state_dir = Config.load().state_dir
    key = make_key(state_dir)
    written = write(Path(args.folder).expanduser(), args.family_url, args.console_url, key)
    for path, signed in written:
        print(f"  {'✓' if signed else '·'} {path}" + ("" if signed else "  (not signed)"))
    print("\nAirDrop them to the iPhone or iPad, or open them on another Mac, and say "
          "\"Hey Siri\" with a Shortcut's name. Spectrum backup and Ask Spectrum carry "
          "a key: keep them to yourself. Making them again turns the old ones away.")
    if not all(signed for _, signed in written):
        print("Some could not be signed on this Mac; the device opening them must allow "
              "untrusted Shortcuts.", file=sys.stderr)
    return 0
