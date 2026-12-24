"""The software the AI models run on, kept outside the app.

It used to be installed inside Ninaivu.app, so every update removed it."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from ninaivu.media import components, model_catalog, packages


@pytest.fixture()
def installed_copy(monkeypatch, tmp_path):
    """This Ninaivu, taken for the app, with its models in *tmp_path*."""
    before = list(sys.path)
    monkeypatch.setattr(model_catalog, "is_installed_copy", lambda folder: True)
    model_catalog.configure(tmp_path / "ai-models")
    yield tmp_path / "ai-models" / "packages"
    monkeypatch.undo()
    model_catalog.configure(None)
    sys.path[:] = before


def _put(name: str, version: str, requires: tuple[str, ...] = ()) -> Path:
    site = packages.site_folder()
    (site / name).mkdir(parents=True)
    (site / name / "__init__.py").write_text(f"__version__ = '{version}'\n")
    info = site / f"{name}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                                   + "".join(f"Requires-Dist: {r}\n" for r in requires))
    import importlib
    importlib.invalidate_caches()
    return site


def test_a_checkout_installs_into_its_own_environment():
    assert packages.prefix() is None
    assert packages.pip_arguments() == [] and packages.pip_environment() is None
    assert "--prefix" not in components.install_command("llama_cpp")


def test_the_app_keeps_them_beside_the_models(installed_copy):
    command = components.install_command("llama_cpp")
    assert command[command.index("--prefix") + 1] == str(installed_copy)
    assert ".app" not in str(installed_copy)
    assert packages.pip_environment()["PYTHONPATH"] == str(packages.site_folder())
    # Every step, the ones before the package itself too.
    assert all("--prefix" in step for step in components.install_steps("transformers"))


def test_what_is_there_is_used_and_never_before_the_programs_own(installed_copy):
    assert sys.path[-1] == str(packages.site_folder())
    _put("toyrunner", "1.0")
    import toyrunner
    assert toyrunner.__version__ == "1.0"
    sys.modules.pop("toyrunner")


def test_moving_the_models_folder_moves_it(installed_copy, tmp_path):
    old = str(packages.site_folder())
    model_catalog.configure(tmp_path / "elsewhere")
    assert old not in sys.path and sys.path[-1].startswith(str(tmp_path / "elsewhere"))


def test_the_programs_own_packages_are_held_even_when_asked_for(installed_copy):
    _put("toyrunner", "1.0")
    held = components.held_versions(["numpy", "toyrunner"])
    assert any(line.lower().startswith("numpy==") for line in held)
    assert not any(line.startswith("toyrunner==") for line in held), "ours to bring up to date"


def test_one_left_behind_by_an_update_is_offered_again(installed_copy, monkeypatch):
    _put("toyrunner", "1.0", ("toyneeds>=2",))
    entry = {"kind": "package", "label": "Toy", "used_for": "Testing", "requirement": "toyrunner>=1",
             "present": components._package_present("toyrunner")}
    monkeypatch.setitem(components.CATALOGUE, "toy", entry)
    assert not components.is_present("toy"), "what it needs did not come along"
    assert components.outgrown("toy")
    _put("toyneeds", "2.1")
    packages._checked.clear()
    assert components.is_present("toy") and not components.outgrown("toy")
    monkeypatch.setitem(components.CATALOGUE, "toy", {**entry, "requirement": "toyrunner>=1.5"})
    assert not components.is_present("toy"), "the new version asks for a newer one"


def test_pip_is_told_what_is_already_there(installed_copy, monkeypatch):
    import io
    seen = {}

    class Process:
        pid = None
        stdout = io.StringIO("")

        def wait(self, timeout=None):
            return 0

    def runner(step, **kwargs):
        seen.update(kwargs)
        return Process()
    installs = components.Installs()
    installs.start("toy", [sys.executable, "-m", "pip", "install", "toy"], runner=runner)
    for _ in range(100):
        if installs.state("toy")["status"] == "installed":
            break
        __import__("time").sleep(0.02)
    assert seen["env"]["PYTHONPATH"] == str(packages.site_folder())
