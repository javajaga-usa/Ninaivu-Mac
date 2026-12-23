"""Starting Ninaivu when somebody signs in to this Mac.

Ninaivu ran only while somebody had started it. A Mac restarted by an update,
or after a power cut, came back without it, and the family app was down until
somebody opened Ninaivu. Turned on (the control panel's "Start Ninaivu when I
sign in", or ``--enable`` here), a LaunchAgent in ~/Library/LaunchAgents
starts it when the user signs in (System Settings lists it under Login Items).

The agent runs this module with ``--start``, which starts Ninaivu the way the
control panel does, with the arguments it last ran with.
It starts it once and does not keep it alive, so Stop in the panel stays
stopped. It first waits, a couple of minutes at most, for two things that
arrive a few seconds after sign-in: a network address, without which the name
ninaivu.local is never announced for the whole run, and the library drive.

    python -m ninaivu.desktop.autostart --enable | --disable | --status | --start
"""
from __future__ import annotations

import argparse
import os
import plistlib
import sys
import time
from pathlib import Path
from typing import Callable

#: The LaunchAgent's name.
LABEL = "local.ninaivu.start"


#: How long --start waits for the network and for the library drive, each.
PATIENCE = 120.0


def ninaivu_root() -> Path:
    from .control import ninaivu_root as where
    return where()


def supported(platform: str | None = None) -> bool:
    return (platform or sys.platform) == "darwin"


def agent_path(home: Path | None = None) -> Path:
    return Path(home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def command(root: Path, platform: str | None = None) -> list[str]:
    from .control import python_for_server
    python = python_for_server(root, platform or sys.platform)
    return [str(python), "-m", "ninaivu.desktop.autostart", "--start"]


def log_path(home: Path | None = None) -> Path:
    """The sign-in log, in ~/Library/Logs rather than beside the checkout.

    launchd opens it itself, before Python runs, and macOS does not let
    launchd into Documents, Desktop or Downloads: with the log in a checkout
    there, the agent ended with EX_CONFIG (78) and Ninaivu never started."""
    return Path(home or Path.home()) / "Library" / "Logs" / "Ninaivu" / "autostart.log"


def launch_agent(root: Path, home: Path | None = None) -> dict:
    """The LaunchAgent. No KeepAlive: launchd would start Ninaivu again the
    moment somebody stopped it."""
    # launchd makes and appends to this log itself, at its own permissions:
    # tidy_log() keeps it owner-only and bounded each time the agent starts.
    log = str(log_path(home))
    agent = {
        "Label": LABEL,
        "ProgramArguments": command(root, "darwin"),
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }
    # launchd starts the agent with an empty environment. The app's launcher
    # says where its files and its Python are; without the same two here,
    # the sign-in start looked for a .venv inside the signed app bundle.
    # The portable app's folders too: started without them, it would open
    # an empty Ninaivu in ~/.ninaivu rather than the folder's own library.
    carried = {name: os.environ[name] for name in (
        "NINAIVU_HOME", "NINAIVU_PYTHON", "NINAIVU_STATE_DIR", "NINAIVU_AI_MODELS_DIR",
        "NINAIVU_LOG_DIR", "NINAIVU_PORTABLE") if os.environ.get(name)}
    if carried:
        agent["EnvironmentVariables"] = carried
    return agent


def enabled(home: Path | None = None, platform: str | None = None) -> bool:
    return supported(platform) and agent_path(home).is_file()


def enable(root: Path | None = None, home: Path | None = None,
           platform: str | None = None) -> str:
    if not supported(platform):
        raise RuntimeError("Starting at sign-in is supported on macOS.")
    root = Path(root or ninaivu_root())
    path = agent_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    from .control import private_folder
    private_folder(log_path(home).parent)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(plistlib.dumps(launch_agent(root, home)))
    temporary.replace(path)
    return "Ninaivu will start when you sign in to this Mac."


def disable(home: Path | None = None, platform: str | None = None) -> str:
    if supported(platform):
        agent_path(home).unlink(missing_ok=True)
    return "Ninaivu will not start by itself when you sign in."


def wait_for(ready: Callable[[], bool], patience: float = PATIENCE, step: float = 2.0,
             clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep) -> bool:
    """Ask *ready* until it says yes or *patience* runs out."""
    deadline = clock() + patience
    while True:
        try:
            if ready():
                return True
        except Exception:                             # noqa: BLE001 - not ready yet
            pass
        if clock() >= deadline:
            return False
        sleep(step)


def say(message: str) -> None:
    print(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {message}', flush=True)


def start(controller=None, addresses=None, libraries_here=None,
          wait: Callable[..., bool] = wait_for) -> str:
    """Start Ninaivu as the control panel would, once the computer is ready."""
    if addresses is None:
        from ..utils.tls import lan_addresses          # noqa: PLC0415
        addresses = lan_addresses
    if libraries_here is None:
        from ..server.config import Config             # noqa: PLC0415
        from ..storage import roots as roots_kit       # noqa: PLC0415
        cfg = Config.load()

        def libraries_here():
            return all(roots_kit.available(root) for root in cfg.roots)
    if not wait(lambda: bool(addresses())):
        say("no network address after two minutes; starting anyway, reachable "
            "on this computer, and by name once Ninaivu is restarted")
    if not wait(libraries_here):
        say("a library folder is still not there; starting anyway, and the "
            "photographs on it appear when it is")
    if controller is None:
        from .control import Controller                # noqa: PLC0415
        controller = Controller()
    return controller.start()


def tidy_log(home: Path | None = None) -> None:
    """The sign-in log, owner-only and under the size the other logs keep to.

    launchd holds it open for this very process, appending: so it is emptied
    in place when it has grown, never moved — a moved file would go on
    growing under its new name.
    """
    from .control import private_folder, trim_log
    log = log_path(home)
    try:
        private_folder(log.parent)
    except OSError:
        return
    trim_log(log, rotate=False)
    if os.name == "posix" and log.exists():
        try:
            os.chmod(log, 0o600)
        except OSError:
            pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    action = parser.add_mutually_exclusive_group(required=True)
    for name in ("start", "enable", "disable", "status"):
        action.add_argument(f"--{name}", action="store_true")
    args = parser.parse_args(argv)
    if args.status:
        print("on" if enabled() else "off")
    elif args.enable:
        print(enable())
    elif args.disable:
        print(disable())
    else:
        from .portable import settle_quietly
        settle_quietly()
        os.chdir(ninaivu_root())
        tidy_log()
        say("signed in: starting Ninaivu")
        try:
            say(start())
        except Exception:                             # noqa: BLE001
            import traceback                          # noqa: PLC0415
            say("could not start Ninaivu\n" + traceback.format_exc())
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
