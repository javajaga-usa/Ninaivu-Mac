"""The launcher says why it cannot make its .venv, instead of limping on.

On MX Linux a checkout on the live USB's storage partition (FAT or exFAT)
could not take the lib64 -> lib link venv makes on 64-bit Linux. The launcher
fell back to the system python3, which on Debian has no pip, and ended on
"Ninaivu needs Flask, Pillow and NumPy to run" with the cause scrolled away.
"""

import errno
import os
import shlex
import shutil
import subprocess
import sys
import venv
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "launcher"))     # start.py lives there

import start  # noqa: E402

posix_only = pytest.mark.skipif(os.name == "nt", reason="venv makes no links on Windows")


@posix_only
def test_shell_launcher_reuses_workspace_python_without_system_python(tmp_path):
    root = tmp_path / "Workspace with spaces"
    launcher = root / "launcher"
    launcher.mkdir(parents=True)
    shutil.copyfile(ROOT / "launcher" / "start.sh", launcher / "start.sh")
    marker = root / "selected-python"
    python = root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(
        '#!/bin/sh\n[ "$1" != -c ] || exit 0\n'
        f'printf "%s\\n" "$@" > {shlex.quote(str(marker))}\n'
    )
    python.chmod(0o755)
    subprocess.run(["sh", str(launcher / "start.sh"), "--setup-only"],
                   cwd=tmp_path, check=True, timeout=30)
    assert marker.read_text().splitlines() == ["launcher/start.py", "--setup-only"]


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    """A checkout with no .venv yet, run by a python3 that is not in one."""
    monkeypatch.setattr(start, "VENV_DIR", tmp_path / ".venv")
    monkeypatch.setattr(start, "HERE", tmp_path)
    monkeypatch.setattr(start, "in_virtualenv", lambda: False)
    monkeypatch.delenv("NINAIVU_NO_VENV", raising=False)
    return tmp_path


@posix_only
def test_a_drive_without_links_names_the_fix(fresh, monkeypatch, capsys):
    def refuse(self, env_dir):
        Path(env_dir, "lib").mkdir(parents=True)
        raise PermissionError(errno.EPERM, "Operation not permitted", "lib")
    monkeypatch.setattr(venv.EnvBuilder, "create", refuse)

    with pytest.raises(SystemExit):
        start.ensure_venv()
    assert "~/Ninaivu" in capsys.readouterr().err
    assert not (fresh / ".venv").exists(), "the half-made .venv was left behind"


def test_a_python_without_venv_support_names_the_package(fresh, monkeypatch, capsys):
    real = start.importlib.util.find_spec
    monkeypatch.setattr(start.importlib.util, "find_spec",
                        lambda name, *a: None if name == "ensurepip" else real(name, *a))

    with pytest.raises(SystemExit):
        start.ensure_venv()
    assert "sudo apt install python3-venv" in capsys.readouterr().err


def test_other_failures_still_fall_back(fresh, monkeypatch):
    def broken(self, env_dir):
        raise RuntimeError("something else")
    monkeypatch.setattr(venv.EnvBuilder, "create", broken)

    assert start.ensure_venv() == Path(sys.executable)


def _fake_venv(root, script):
    """A .venv whose python is a script, so it can claim any version."""
    python = start.venv_python(root / ".venv")
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n" + script)
    python.chmod(0o755)
    (root / ".venv" / "lib").mkdir()
    (root / ".venv" / "lib" / "old-package").write_text("x")
    return python


@posix_only
def test_a_venv_from_an_older_python_is_made_again(fresh, monkeypatch, capsys):
    """4.1 needs Python 3.14. A checkout updated from 4.0 still has the .venv
    its Python 3.12 made, and the launcher went on to run Ninaivu in it."""
    _fake_venv(fresh, "echo 1\n")          # answers the question "too old?" with yes
    made = []

    def create(self, env_dir):
        made.append(Path(env_dir))
        python = start.venv_python(Path(env_dir))
        python.parent.mkdir(parents=True)
        python.write_text("")
    monkeypatch.setattr(venv.EnvBuilder, "create", create)

    assert start.ensure_venv() == start.venv_python(fresh / ".venv")
    assert made == [fresh / ".venv"]
    assert not (fresh / ".venv" / "lib" / "old-package").exists()
    assert "older" in capsys.readouterr().out


@posix_only
@pytest.mark.parametrize("script", ["echo 0\n", "exit 3\n"])
def test_a_venv_that_is_new_enough_or_broken_is_left_alone(fresh, monkeypatch, script):
    python = _fake_venv(fresh, script)
    monkeypatch.setattr(venv.EnvBuilder, "create",
                        lambda self, env_dir: pytest.fail("the .venv was made again"))

    assert start.ensure_venv() == python
    assert (fresh / ".venv" / "lib" / "old-package").exists()


def test_the_floor_is_the_same_everywhere():
    """One number, written in six places that cannot import each other."""
    import re
    floor = start.MIN_PYTHON
    assert floor == (3, 15)
    want = f">={floor[0]}.{floor[1]}"
    for path in ("pyproject.toml", "extensions/gemini/pyproject.toml",
                 "extensions/creative-studio/pyproject.toml"):
        assert f'requires-python = "{want}"' in (ROOT / path).read_text(), path
    for path in ("launcher/install-python-mac.sh", "launcher/Ninaivu.command"):
        found = re.findall(r"version_info >= \((\d+), (\d+)\)", (ROOT / path).read_text())
        assert found and all((int(a), int(b)) == floor for a, b in found), path


# The Control Panel's window needs Tk, and Tk is not a pip package
# ---------------------------------------------------------------------------

def test_the_launcher_installs_tk_itself_when_it_is_missing(monkeypatch, capsys):
    """Tk arrives with Homebrew's python-tk formula, and installing it is the
    launcher's own setup — not an errand for the person."""
    monkeypatch.setattr(start.sys, "platform", "darwin")
    probes = []

    def fake_run(argv, **kwargs):
        if argv[0] == "/opt/homebrew/bin/brew":
            assert argv[1:] == ["install", "python-tk@3.15"]
            assert kwargs["env"]["HOMEBREW_NO_AUTO_UPDATE"] == "1"
            return SimpleNamespace(returncode=0, stdout="")
        if argv[2] == "import tkinter":
            probes.append(argv)
            return SimpleNamespace(returncode=0 if len(probes) > 1 else 1, stdout="")
        if "version_info" in argv[2]:
            return SimpleNamespace(returncode=0, stdout="3.15\n")
        raise AssertionError(f"unexpected subprocess call: {argv}")

    monkeypatch.setattr(start.subprocess, "run", fake_run)
    monkeypatch.setattr(start.shutil, "which",
                        lambda name: "/opt/homebrew/bin/brew" if name == "brew" else None)

    start.ensure_tk(Path("/opt/homebrew/bin/python3.15"))

    assert len(probes) == 2, "Tk is probed before and after the install"
    assert "python-tk@3.15" in capsys.readouterr().out


def test_a_tk_that_is_already_there_leaves_brew_alone(monkeypatch, capsys):
    monkeypatch.setattr(start.sys, "platform", "darwin")
    monkeypatch.setattr(start.subprocess, "run",
                        lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout=""))
    monkeypatch.setattr(start.shutil, "which",
                        lambda name: pytest.fail("brew was asked about"))

    start.ensure_tk(Path("/opt/homebrew/bin/python3.15"))

    assert capsys.readouterr().out == ""


def test_without_homebrew_the_warning_names_python_org(monkeypatch, capsys):
    monkeypatch.setattr(start.sys, "platform", "darwin")
    monkeypatch.setattr(start.subprocess, "run",
                        lambda argv, **kwargs: SimpleNamespace(returncode=1, stdout=""))
    monkeypatch.setattr(start.shutil, "which", lambda name: None)
    monkeypatch.setattr(start.os, "access", lambda path, mode: False)

    start.ensure_tk(Path("/opt/homebrew/bin/python3.15"))

    said = capsys.readouterr().out
    assert "python.org/downloads/macos" in said
    assert "Tk" in said

