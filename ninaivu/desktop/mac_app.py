"""Ninaivu.app for a checkout.

macOS gives Siri, Spotlight, desktop widgets, a name in Notification Centre
and a place in the Dock to apps, not to a folder with a Python in it. The
portable download is an app; a checkout was not, so a household running from
one had none of those. This makes the checkout its own Ninaivu.app: the same
Swift program (installers/macos/build.sh ``--checkout``), with no Python in
it, running this folder's ``.venv``. It takes a few seconds and downloads
nothing; it needs Apple's Swift compiler, from Xcode or its Command Line
Tools.

It is put in the Applications folder, or the account's own
(``~/Applications``) when something else has the name there. An app this did
not make, or made for another folder that is still there, is never replaced.
It is made again when what it is made from changes.

    python -m ninaivu.desktop.mac_app --open     make it if need be, and open it
    python -m ninaivu.desktop.mac_app --make | --status | --remove
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

NAME = "Ninaivu.app"
#: Inside an app this made: which checkout for, and from what.
MARK = Path("Contents") / "Resources" / "ninaivu-checkout.json"
#: "0" makes and opens no app (the tests).
SWITCH = "NINAIVU_MAC_APP"
#: What the app is made from, under installers/macos.
SOURCES = ("build.sh", "checkout_launcher.sh", "ninaivu_intents.swift", "ninaivu_widgets.swift",
           "widgets.entitlements", "panel/*.swift", "ninaivu.iconset/*.png")
LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
              "LaunchServices.framework/Support/lsregister")


class NotMade(RuntimeError):
    """Why there is no app, in words for the person."""


def supported(root: Path) -> bool:
    """Whether *root* is a checkout on a Mac that may have an app made."""
    return (sys.platform == "darwin"
            and os.environ.get(SWITCH, "").strip() != "0" and not os.environ.get("CI")
            and (root / "installers" / "macos" / "build.sh").is_file()
            and (root / ".venv" / "bin" / "python").exists())


def stamp(root: Path) -> str:
    """A fingerprint of everything the app is made from."""
    digest = hashlib.sha256()
    folder = root / "installers" / "macos"
    for pattern in SOURCES:
        for path in sorted(folder.glob(pattern)):
            digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    digest.update((root / "ninaivu" / "__init__.py").read_bytes())      # the version
    return digest.hexdigest()


def read_mark(app: Path) -> dict[str, str] | None:
    """What an app this made says of itself; None for any other."""
    try:
        mark = json.loads((app / MARK).read_text(encoding="utf-8"))
        return {"root": str(mark["root"]), "stamp": str(mark["stamp"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def folders() -> tuple[Path, ...]:
    return Path("/Applications"), Path.home() / "Applications"


def _ours(app: Path, root: Path) -> bool:
    """Made by this for *root*, or for a folder that has gone since: moved
    or renamed, most likely to *root*."""
    mark = read_mark(app)
    if mark is None:
        return False
    made_for = Path(mark["root"])
    return not made_for.exists() or made_for.resolve() == root.resolve()


def installed(root: Path) -> Path | None:
    """This checkout's app, where it is there."""
    return next((folder / NAME for folder in folders() if _ours(folder / NAME, root)), None)


def place(root: Path) -> Path:
    """Where this checkout's app is, or is to go."""
    found = installed(root)
    if found is not None:
        return found
    for folder in folders():
        app = folder / NAME
        if app.exists() or app.is_symlink():
            continue                                    # somebody else's
        try:
            folder.mkdir(exist_ok=True)
        except OSError:
            continue
        if os.access(folder, os.W_OK):
            return app
    raise NotMade("There is another Ninaivu.app in the Applications folders already, and it was "
                  "left alone.")


def current(root: Path) -> Path | None:
    """This checkout's app when it is there and up to date."""
    app = installed(root)
    if app is None:
        return None
    mark = read_mark(app) or {}
    return app if mark.get("stamp") == stamp(root) and mark.get("root") == str(root) else None


def make(root: Path) -> Path:
    """Make the app and put it in place. Raises :class:`NotMade`."""
    if not supported(root):
        raise NotMade("Ninaivu.app is made only for a checkout on a Mac that has been set up.")
    target = place(root)
    env = dict(os.environ)
    env["PATH"] = f"{root / '.venv' / 'bin'}:{env.get('PATH', '/usr/bin:/bin:/usr/sbin:/sbin')}"
    env["NINAIVU_CHECKOUT_MARK"] = json.dumps({"root": str(root), "stamp": stamp(root)})
    # Beside where it goes, so that putting it in place is a rename.
    with tempfile.TemporaryDirectory(prefix=".ninaivu-", dir=target.parent) as made_in:
        try:
            done = subprocess.run(
                ["/bin/bash", str(root / "installers" / "macos" / "build.sh"), "--checkout", made_in],
                env=env, capture_output=True, text=True, timeout=600, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise NotMade(f"Ninaivu.app could not be made: {exc}") from exc
        made = Path(made_in) / NAME
        if done.returncode != 0 or read_mark(made) is None:
            log.warning("Ninaivu.app was not made:\n%s", (done.stderr or done.stdout)[-4000:])
            raise NotMade("Ninaivu.app could not be made. It needs Apple's Swift compiler: "
                          "xcode-select --install")
        before = Path(made_in) / "before.app"
        if target.exists():
            target.rename(before)                       # one that is open goes on from there
        try:
            made.rename(target)
        except OSError as exc:
            if before.exists():
                before.rename(target)
            raise NotMade(f"Ninaivu.app could not be put in {target.parent}: {exc}") from exc
    _register(target)
    return target


def _register(app: Path, gone: bool = False) -> None:
    """Tell macOS now, rather than when it next looks."""
    try:
        subprocess.run([LSREGISTER, *(["-u"] if gone else ["-f"]), str(app)],
                       capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        log.debug("could not tell Launch Services", exc_info=True)


def remove(root: Path) -> Path | None:
    """Take this checkout's app away again."""
    app = installed(root)
    if app is not None:
        _register(app, gone=True)
        shutil.rmtree(app)
    return app


def open_app(root: Path) -> bool:
    """Open this checkout's app, made first when it is not there or is out
    of date. False when there is none to open."""
    if not supported(root):
        return False
    try:
        app = current(root) or make(root)
    except NotMade as exc:
        log.warning("%s", exc)
        found = installed(root)                         # an older one still opens
        if found is None:
            return False
        app = found
    return subprocess.run(["/usr/bin/open", str(app)], check=False).returncode == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ninaivu.desktop.mac_app",
                                     description="Ninaivu.app for this checkout.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--open", action="store_true", help="open it, made first if need be")
    group.add_argument("--make", action="store_true", help="make it (again)")
    group.add_argument("--status", action="store_true", help="say where it is")
    group.add_argument("--remove", action="store_true", help="take it away")
    options = parser.parse_args(argv)
    from .control import ninaivu_root                   # noqa: PLC0415
    root = ninaivu_root()
    if options.open:
        if open_app(root):
            return 0
        from .app import main as tk_panel               # noqa: PLC0415
        return tk_panel([])
    if options.make:
        try:
            print(make(root))
        except NotMade as exc:
            print(exc, file=sys.stderr)
            return 1
    elif options.remove:
        gone = remove(root)
        print(f"Removed {gone}" if gone else "There was none.")
    else:
        app = installed(root)
        print("There is none." if app is None else
              f"{app}{'' if current(root) else ' (out of date; it is made again when Ninaivu next opens)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
