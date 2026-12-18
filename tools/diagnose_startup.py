"""Temporary: where does the fixture app stop starting on a CI Mac?

The browser job on the macos-15 runners says only "Home app failed to start
in time" and then stops. This script asks the same questions the runner's
failure asks -- does the app answer /api/status within 30 s? -- and when it
does not, it grabs the answer from the stuck process itself: a native stack
sample, what the app printed, and how long each name-resolution call took.
Deleted once the browser job is green; run by .github/workflows/diagnose.yml.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

#: The same stand-in the browser fixture uses (tests/run_browser_tests.py),
#: so what is diagnosed is what the tests actually start.
SERVE = (
    "import runpy, sys\n"
    "from ninaivu.server import features\n"
    "real = features.model_ready\n"
    "features.model_ready = lambda need: need in ('speech', 'looking', "
    "'colour') or real(need)\n"
    "sys.argv[0] = 'ninaivu'\n"
    "runpy.run_module('ninaivu', run_name='__main__', alter_sys=True)\n"
)


def section(title: str) -> None:
    print(f"\n=============== {title} ===============", flush=True)


def sh(cmd: list[str], timeout: float = 30.0) -> None:
    shown = " ".join(str(c) for c in cmd)
    print(f"$ {shown}", flush=True)
    try:
        done = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout)
    except subprocess.TimeoutExpired:
        print("(timed out)", flush=True)
        return
    except OSError as exc:
        print(f"(could not run: {exc!r})", flush=True)
        return
    out = ((done.stdout or "") + (done.stderr or "")).strip()
    if out:
        print(out, flush=True)
    if done.returncode:
        print(f"(exit {done.returncode})", flush=True)


def the_machine() -> None:
    section("the machine")
    name = socket.gethostname()
    print(f"socket.gethostname(): {name!r}", flush=True)
    sh(["sw_vers"])
    sh(["cat", "/etc/hosts"])
    sh(["scutil", "--get", "HostName"])
    sh(["scutil", "--get", "LocalHostName"])
    sh(["scutil", "--get", "ComputerName"])
    sh(["dscacheutil", "-q", "host", "-a", "name", name])
    sh(["ls", "/etc/resolver"], timeout=10)


def time_a_resolution(label: str, code: str, limit: float = 75.0) -> None:
    """Run *code* in its own process; report how long it took, or that it hung."""
    section(f"timing: {label}")
    out = Path(tempfile.gettempdir()) / "diag-resolution.log"
    with out.open("w") as pipe:
        proc = subprocess.Popen([sys.executable, "-c", code],
                                stdout=pipe, stderr=subprocess.STDOUT)
        try:
            proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            print(f"!!! still not answered after {limit:.0f}s — killed",
                  flush=True)
    text = out.read_text(errors="replace").strip()
    if text:
        print(text, flush=True)
    else:
        print("(printed nothing at all)", flush=True)


def the_names() -> None:
    name = socket.gethostname()
    time_a_resolution(
        "getaddrinfo(gethostname(), AF_INET)",
        "import socket, time\n"
        "t = time.time()\n"
        "try:\n"
        "    r = socket.getaddrinfo(socket.gethostname(), None, "
        "socket.AF_INET)\n"
        "    print(f'{time.time()-t:.2f}s -> "
        "{sorted({x[4][0] for x in r})}')\n"
        "except Exception as exc:\n"
        "    print(f'{time.time()-t:.2f}s -> FAILED {exc!r}')\n",
    )
    time_a_resolution(
        "getfqdn()",
        "import socket, time\n"
        "t = time.time()\n"
        "try:\n"
        "    print(f'{time.time()-t:.2f}s -> {socket.getfqdn()!r}')\n"
        "except Exception as exc:\n"
        "    print(f'{time.time()-t:.2f}s -> FAILED {exc!r}')\n",
    )
    time_a_resolution(
        "getaddrinfo of a name that is not .local (control)",
        "import socket, time\n"
        "t = time.time()\n"
        "try:\n"
        "    r = socket.getaddrinfo('localhost', None, socket.AF_INET)\n"
        "    print(f'{time.time()-t:.2f}s -> "
        "{sorted({x[4][0] for x in r})}')\n"
        "except Exception as exc:\n"
        "    print(f'{time.time()-t:.2f}s -> FAILED {exc!r}')\n",
    )


def launch(variant: str, extra_env: dict[str, str] | None = None,
           extra_args: tuple[str, ...] = (), port: int = 49223) -> bool:
    """Start the app exactly the way the fixture does; say whether it answered.

    When it did not, the stuck process is sampled before it is killed, so the
    stack shows where the start is held.
    """
    section(f"launch: {variant}")
    home_dir = Path(tempfile.mkdtemp(prefix="diag-")).resolve()
    lib = home_dir / "lib"
    lib.mkdir()
    (lib / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 70000)
    state = home_dir / "state"
    state.mkdir()
    env = os.environ.copy()
    env.update({
        "NINAIVU_STATE_DIR": str(state),
        "PYTHONUNBUFFERED": "1",
        "NINAIVU_MIN_MEDIA_BYTES": "0",
        "NINAIVU_STRAIGHTEN_AUTO": "0",
    })
    if extra_env:
        env.update(extra_env)
    cmd = [sys.executable, "-c", SERVE, str(lib), "--ai", "off",
           "--no-watch", "--admin", "dad:correcthorse1",
           "--port", str(port), "--admin-port", str(port + 1), *extra_args]
    print(f"cwd: {home_dir}", flush=True)
    app_out = (home_dir / "app.out").open("w")
    proc = subprocess.Popen(cmd, cwd=str(home_dir), env=env,
                            stdout=app_out, stderr=subprocess.STDOUT)
    started = time.time()
    ready = False
    deadline = started + 30.0
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/status",
                    timeout=1.0) as resp:
                if resp.status == 200:
                    ready = True
                    break
        except Exception:
            time.sleep(0.3)
    print(f"the app {'is answering' if ready else 'did NOT answer'} "
          f"within 30 s (process {'alive' if proc.poll() is None else 'gone'})",
          flush=True)
    if not ready and proc.poll() is None:
        pid = proc.pid
        sh(["ps", "-o", "pid,stat,%cpu,time,command", "-p", str(pid)],
           timeout=15)
        sample = Path(tempfile.gettempdir()) / f"diag-sample-{variant}.txt"
        sh(["sample", str(pid), "3", "-file", str(sample)], timeout=120)
        try:
            text = sample.read_text(errors="replace")
            # The call graph of every thread; the interesting part is usually
            # near the top, so that is what is shown.
            print(text[:9000], flush=True)
        except OSError:
            print("(no sample file)", flush=True)
    proc.kill()
    proc.wait()
    app_out.close()
    try:
        printed = (home_dir / "app.out").read_text(errors="replace").strip()
    except OSError:
        printed = ""
    section(f"what the app printed ({variant})")
    print(printed or "(nothing at all)", flush=True)
    return ready


def main() -> int:
    the_machine()
    the_names()
    results = {
        "default host 0.0.0.0, as the fixture starts it":
            launch("default", port=49223),
        "NINAIVU_HOST=127.0.0.1 (no LAN names, no mDNS)":
            launch("local-only", extra_env={"NINAIVU_HOST": "127.0.0.1"},
                   port=49233),
        "--no-mdns, host 0.0.0.0":
            launch("no-mdns", extra_args=("--no-mdns",), port=49243),
    }
    section("summary")
    for what, ready in results.items():
        print(f"  {'answered' if ready else 'NEVER ANSWERED'}: {what}",
              flush=True)
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())