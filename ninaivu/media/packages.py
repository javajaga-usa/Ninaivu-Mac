"""Where the optional Python packages of an installed Ninaivu are kept.

Extras used to be installed into the Python Ninaivu runs on. For the Mac app
that is inside ``Ninaivu.app``, which every update replaces whole: the
language runner, the speech reader and the Tamil voice's PyTorch went with
the old app, and nothing said so. They are kept beside the AI models instead
(``ai-models/packages``), which an update never touches, and the program
itself is no longer changed after it was built.

A checkout keeps installing into its own environment, which is nobody's to
replace.

The folder comes *last* on ``sys.path``: what Ninaivu ships with always wins
over a copy of the same package here, so nothing installed can change what
the gallery runs on.
"""
from __future__ import annotations

import importlib
import logging
import os
import re
import sys
from importlib import metadata
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger(__name__)

#: What :func:`activate` put on ``sys.path``, so a models folder that is
#: moved in the settings takes its old entry with it.
_active: str | None = None


def prefix() -> Path | None:
    """The folder pip installs into, or None for a checkout, which has an
    environment of its own."""
    from . import model_catalog                            # noqa: PLC0415
    if not model_catalog.is_installed_copy(Path(__file__).resolve().parents[2]):
        return None
    return model_catalog.models_root() / "packages"


def site_folder() -> Path | None:
    """The packages for the Python running now. Compiled packages fit one
    Python version only, so each has a folder of its own, as pip lays it out."""
    base = prefix()
    if base is None:
        return None
    return base / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages"


def activate() -> None:
    """Let this process import what is installed there. Called wherever the
    models folder is set: the server, the model host and the workers."""
    global _active
    folder = site_folder()
    wanted = str(folder) if folder else None
    if wanted == _active and (wanted is None or wanted in sys.path):
        return
    if _active and _active in sys.path:
        sys.path.remove(_active)
    if wanted and wanted not in sys.path:
        sys.path.append(wanted)
    _active = wanted
    importlib.invalidate_caches()


def pip_arguments() -> list[str]:
    """What tells pip where to install: nothing, for a checkout."""
    base = prefix()
    return ["--prefix", str(base)] if base else []


def pip_environment() -> dict[str, str] | None:
    """The environment pip runs in, with what is already in the folder
    counted as installed. None for a checkout: its own is right."""
    folder = site_folder()
    if folder is None:
        return None
    return {**os.environ, "PYTHONPATH": str(folder)}


def is_here(dist: Any) -> bool:
    """Whether *dist* is one of ours rather than the program's own."""
    folder = site_folder()
    if folder is None:
        return False
    try:
        return Path(str(dist.locate_file(""))).resolve() == folder.resolve()
    except (OSError, ValueError):
        return False


_checked: dict[tuple, bool] = {}


def fits(requirements: Iterable[str], *, follow: bool = True) -> bool:
    """Whether what is installed still meets *requirements*.

    Kept across updates, a package can be left behind by one: the new Ninaivu
    asks for a newer version, or no longer ships something the package used.
    Found out here, it is offered again instead of failing when it is used.
    Always true for a checkout, and for a package the program brings itself.
    """
    folder = site_folder()
    if folder is None or not folder.is_dir():
        return True
    wanted = tuple(requirements)
    key = (str(folder), folder.stat().st_mtime_ns, wanted, follow)
    if key not in _checked:
        _checked.clear() if len(_checked) > 100 else None
        _checked[key] = _fits(wanted, follow)
    return _checked[key]


def _fits(requirements: tuple[str, ...], follow: bool) -> bool:
    try:
        from packaging.requirements import InvalidRequirement, Requirement  # noqa: PLC0415
    except ImportError:                                    # pragma: no cover
        return True
    seen: set[str] = set()
    todo = list(requirements)
    while todo:
        text = todo.pop()
        try:
            need = Requirement(text)
        except InvalidRequirement:
            continue
        if need.marker is not None and not need.marker.evaluate({"extra": ""}):
            continue
        name = re.sub(r"[-_.]+", "-", need.name).lower()
        try:
            dist = metadata.distribution(need.name)
        except metadata.PackageNotFoundError:
            log.info("an installed extra needs %s, which is not here", text)
            return False
        if need.specifier and not need.specifier.contains(dist.version, prereleases=True):
            log.info("an installed extra needs %s; %s is here", text, dist.version)
            return False
        if follow and name not in seen and is_here(dist):
            todo += dist.requires or []
        seen.add(name)
    return True
