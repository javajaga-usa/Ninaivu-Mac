"""The portable builds' inputs are consistent with the code they package: the
entry points exist, the icons are there, the launchers set the folders.
The builds themselves run on the release workflow's Windows, macOS and Linux
runners; this is what can be checked on any machine."""

import importlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MACOS = ROOT / "installers" / "macos"


def _entry_point(spec: str):
    module, _, attr = spec.partition(":")
    return getattr(importlib.import_module(module), attr)


def test_the_mac_app_carries_a_relocatable_python_not_a_venv():
    sh = (MACOS / "build.sh").read_text(encoding="utf-8")
    assert "python-build-standalone" in sh and "install_only" in sh
    assert "venv" not in sh.split("# 1.")[1].split("# 2.")[0].replace("a venv would not do", "")


def test_signing_is_decided_at_job_level():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "if: env.PFX != ''" not in text and "if: env.P12 != ''" not in text
    assert "HAS_PFX: ${{ secrets.WINDOWS_SIGN_PFX_BASE64 != '' }}" in text
    assert "macos-13" not in text


def test_the_build_scripts_fill_in_the_version_from_the_package():
    from ninaivu import __version__
    for sh in (MACOS / "build.sh",):
        text = sh.read_text(encoding="utf-8")
        assert "__version__" in text and "ninaivu/__init__.py" in text
    assert re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "ninaivu" / "__init__.py").read_text()).group(1) == __version__


def test_the_mac_app_opens_the_control_panel_and_keeps_its_files_in_its_folder_or_application_support():
    sh = (MACOS / "build.sh").read_text(encoding="utf-8")
    launcher = (MACOS / "launcher.sh").read_text(encoding="utf-8")
    assert "<key>LSUIElement</key><false/>" in sh, "the Control Panel is a window: in the Dock while open"
    assert '"$here/launcher.sh" "$app/Contents/MacOS/ninaivu"' in sh
    assert 'NINAIVU_HOME="$HOME/Library/Application Support/Ninaivu"' in launcher, "on its own, as an app"
    assert '"$folder/.ninaivu-portable"' in launcher and 'NINAIVU_STATE_DIR="$folder/data"' in launcher
    assert "ninaivu.desktop.app" in launcher and "ninaivu.desktop.tray" not in launcher, \
        "the tray is the Control Panel minimised, not a second program"
    assert "notarytool submit" in sh and "stapler staple" in sh
    assert "ditto -c -k" in sh, "zipped with the bundle's links and attributes kept"
    assert (MACOS / "entitlements.plist").is_file()
    assert (MACOS / "ninaivu.iconset" / "icon_512x512@2x.png").is_file()
    assert (MACOS / "portable" / "README-PORTABLE.txt").is_file()


def test_the_release_workflow_builds_the_platform_downloads_and_signs_only_with_secrets():
    yaml = pytest.importorskip("yaml")
    flow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    # Three downloads: Windows x64, Apple silicon and Linux x64, the last
    # also opened on Debian 13 (Debian 12 is not supported). No arm64 Linux build.
    assert set(flow["jobs"]) == {"gate", "windows", "macos", "linux", "debian", "pair-across",
                                 "release"}
    assert flow["jobs"]["release"]["needs"] == ["gate", "windows", "macos", "linux", "debian",
                                                "pair-across"]
    # GitHub's runners unless a repository variable names one at home (the
    # Mac mini, Apple silicon too; its Linux runners are arm64 as well).
    assert flow["jobs"]["macos"]["runs-on"] == "${{ vars.MAC_RUNNER || 'macos-15' }}", "Apple silicon"
    debian = flow["jobs"]["debian"]
    assert debian["needs"] == "linux" and debian["container"] == "debian:${{ matrix.debian }}"
    assert debian["strategy"]["matrix"]["debian"] == ["13"]
    for job in ("windows", "macos", "linux"):
        assert "strategy" not in flow["jobs"][job], f"{job}: one build, no matrix"
    files = next(s for s in flow["jobs"]["release"]["steps"] if s.get("uses", "").startswith("softprops/"))["with"]["files"]
    for wanted in ("out/windows/*.zip", "out/macos/*.zip", "out/linux/*.deb"):
        assert wanted in files
    assert "out/linux/*.tar.gz" not in files
    assert "arm64-portable.tar" not in files and "linux-arm64" not in files
    for gone in (".exe", ".dmg", ".sh", "ninaivu.rb", "x86_64"):
        assert gone not in files
    signing = [s for job in ("windows", "macos") for s in flow["jobs"][job]["steps"]
               if "signing certificate" in s.get("name", "")]
    assert len(signing) == 2 and all(s.get("if") for s in signing), "signing is skipped without the secret"


# -- no source inside -----------------------------------------------------------

def test_every_installer_compiles_the_source_away():
    """Each build ships Ninaivu as a wheel with the Python compiled to bytecode."""
    for script in (MACOS / "build.sh",):
        assert "strip_sources.py" in script.read_text(encoding="utf-8"), script.name


def test_a_stripped_wheel_installs_and_imports_without_its_source(tmp_path):
    import subprocess
    import sys
    import zipfile
    sys.path.insert(0, str(ROOT / "installers"))
    import strip_sources

    # A small package with a subpackage, a data file and a module that imports a sibling.
    pkg = tmp_path / "src" / "tinypkg"
    (pkg / "sub").mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .core import answer\n__version__ = '1.0'\n")
    (pkg / "core.py").write_text("from pathlib import Path\ndef answer():\n    return (Path(__file__).parent / 'data.txt').read_text().strip()\n")
    (pkg / "sub" / "__init__.py").write_text("WHO = 'sub'\n")
    (pkg / "data.txt").write_text("42\n")
    (tmp_path / "src" / "pyproject.toml").write_text(
        "[build-system]\nrequires=['setuptools']\nbuild-backend='setuptools.build_meta'\n"
        "[project]\nname='tinypkg'\nversion='1.0'\n[tool.setuptools.package-data]\ntinypkg=['*.txt']\n")
    wheels = tmp_path / "wheels"
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--quiet", "--no-deps",
                    "--wheel-dir", str(wheels), str(tmp_path / "src")], check=True)
    wheel = next(wheels.glob("tinypkg-*.whl"))

    compiled, kept = strip_sources.strip(wheel)
    assert compiled == 3 and kept >= 1
    with zipfile.ZipFile(wheel) as inside:
        names = inside.namelist()
        assert not [n for n in names if n.endswith(".py")], "source left inside"
        assert "tinypkg/core.pyc" in names and "tinypkg/sub/__init__.pyc" in names and "tinypkg/data.txt" in names
        record = inside.read(next(n for n in names if n.endswith("RECORD"))).decode()
        assert "tinypkg/core.pyc,sha256=" in record and "core.py," not in record

    target = tmp_path / "site"
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--no-index",
                    "--target", str(target), str(wheel)], check=True)
    assert not list(target.rglob("*.py")), "pip wrote source back"
    out = subprocess.run([sys.executable, "-c", "import tinypkg, tinypkg.sub; print(tinypkg.answer(), tinypkg.sub.WHO)"],
                         cwd=target, env={"PYTHONPATH": str(target), "PATH": ""}, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["42", "sub"]


def test_the_author_is_the_same_everywhere():
    import tomllib
    assert tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["authors"] == [{"name": "Jagadeesh Rajendran"}]
    assert "Jagadeesh Rajendran" in (MACOS / "build.sh").read_text(encoding="utf-8")


# -- the Control Panel is what opens ----------------------------------------------

def test_every_build_opens_the_control_panel():
    mac = (MACOS / "launcher.sh").read_text(encoding="utf-8")
    assert "-m ninaivu.desktop.app" in mac and "desktop.tray" not in mac
    assert "<key>LSUIElement</key><false/>" in (MACOS / "build.sh").read_text(encoding="utf-8"), \
        "a window app shows in the Dock"


def test_the_control_panel_falls_back_to_the_tray_without_tk(monkeypatch):
    from ninaivu.desktop import app
    monkeypatch.setattr(app, "tk", None)
    called = []
    import ninaivu.desktop.tray as tray
    monkeypatch.setattr(tray, "run_alone", lambda: called.append(True) or 7)
    assert app.main([]) == 7 and called == [True]


def test_every_download_is_used_as_a_household_would_before_a_release():
    """tools/check_portable.py, on each build's own runner, and Mugil's two
    computers across Mac, Windows and Linux."""
    yaml = pytest.importorskip("yaml")
    flow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    for job in ("windows", "macos", "linux", "debian"):
        runs = " ".join(s.get("run", "") for s in flow["jobs"][job]["steps"])
        assert "tools/check_portable.py check" in runs, job
        assert "tools/check_portable.py pair" in runs, job
    across = flow["jobs"]["pair-across"]
    pairs = {(e["pair"], e["role"]): e["os"] for e in across["strategy"]["matrix"]["include"]}
    assert pairs == {("mac-linux", "primary"): "macos-15", ("mac-linux", "secondary"): "ubuntu-latest",
                     ("windows-linux", "primary"): "windows-2022",
                     ("windows-linux", "secondary"): "ubuntu-latest",
                     ("mac-windows", "primary"): "macos-15", ("mac-windows", "secondary"): "windows-2022"}
    assert across["strategy"]["fail-fast"] is False, "both halves of a pair run to the end"


def test_each_download_is_checked_by_opening_its_one_starter():
    """tools/check_portable.py opens Ninaivu.exe, Ninaivu.app or the Linux
    folder's ninaivu as a double-click does, and the panel reports how the
    start went (NINAIVU_CHECK_OPEN) before it quits."""
    text = (ROOT / "tools" / "check_portable.py").read_text(encoding="utf-8")
    assert "open_the_starter(portable, photos, logs)" in text
    assert "NINAIVU_CHECK_OPEN" in text
    assert "NINAIVU_CHECK_OPEN" in (ROOT / "ninaivu" / "desktop" / "app.py").read_text(encoding="utf-8")


def test_the_check_finds_each_systems_one_starter(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    check_portable = importlib.import_module("check_portable")
    windows, mac, linux = tmp_path / "w", tmp_path / "m", tmp_path / "l"
    (windows / "app").mkdir(parents=True)
    (windows / "Ninaivu.exe").write_bytes(b"MZ")
    (mac / "Ninaivu.app" / "Contents" / "MacOS").mkdir(parents=True)
    (mac / "Ninaivu.app" / "Contents" / "MacOS" / "ninaivu").write_text("#!/bin/sh\n")
    (linux / "app").mkdir(parents=True)
    (linux / "ninaivu").write_bytes(b"\x7fELF")
    assert check_portable.starter(windows) == windows / "Ninaivu.exe"
    assert check_portable.starter(mac) == mac / "Ninaivu.app" / "Contents" / "MacOS" / "ninaivu"
    assert check_portable.starter(linux) == linux / "ninaivu"
    with pytest.raises(check_portable.Failed):
        check_portable.starter(tmp_path)


def test_the_panel_started_by_the_check_asks_for_the_checks_ports(tmp_path, monkeypatch):
    """#408: the check put --port and --admin-port in the panel's settings,
    the panel leaves those out (they are one start's), and the server it
    started asked for port 80 with --strict-port and ended. The ports are now
    the configured ones, and the panel's start uses them. The folders are
    Ninaivu.exe's (data\\control, data, logs); the server is not started."""
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    check_portable = importlib.import_module("check_portable")
    from types import SimpleNamespace

    from ninaivu.desktop import control
    from ninaivu.server.config import Config

    folder = tmp_path / "Ninaivu-4.0.0-windows-x64-portable"
    data = folder / "data"
    (data / "control").mkdir(parents=True)
    (data / "config.json").write_text('{"cloud_folder_name": "Rajendran"}', encoding="utf-8")
    for name in ("NINAIVU_PORT", "NINAIVU_ADMIN_PORT", "NINAIVU_PYTHON"):
        monkeypatch.delenv(name, raising=False)
    env = dict(NINAIVU_HOME=str(data / "control"), NINAIVU_STATE_DIR=str(data),
               NINAIVU_AI_MODELS_DIR=str(data / "ai-models"), NINAIVU_LOG_DIR=str(folder / "logs"),
               NINAIVU_PORTABLE="1", NINAIVU_PORTABLE_ROOT=str(folder),
               NINAIVU_PROGRAM_DIR=str(folder / "app"))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    portable = SimpleNamespace(env=env, state=data)
    check_portable.set_the_panel_up(portable, tmp_path / "Photos", 45991, 45992)

    started = []

    class Started(Exception):
        pass

    def popen(command, **kwargs):
        started.append((command, kwargs))
        raise Started

    monkeypatch.setattr(control.subprocess, "Popen", popen)
    controller = control.Controller()
    with pytest.raises(Started):
        controller.start()
    command, kwargs = started[0]
    assert command[1:3] == ["-m", "ninaivu"]
    assert str(tmp_path / "Photos") in command and "--strict-port" in command
    # What the server reads its ports from when none is on its command line.
    assert "--port" not in command and "--admin-port" not in command
    monkeypatch.setenv("NINAIVU_STATE_DIR", kwargs["env"]["NINAIVU_STATE_DIR"])
    cfg = Config.load()
    assert (cfg.port, cfg.admin_port) == (45991, 45992)
    assert cfg.cloud_folder_name == "Rajendran", "the household's other settings are kept"
