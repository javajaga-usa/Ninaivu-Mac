"""How hard Ninaivu works this computer: everything at its best.

The Mac edition runs on one machine — an Apple-silicon Mac Studio — and
there is no profile to choose. Every start plans the same way: every logical
core of the processor goes to the background work (the scan's workers and the
analysis threads), the web server gets twice that many threads (between 8 and
32), the image model takes a batch of 64, the cloud uploader sends six files
at once, and the index cache keeps up to 128 MB per connection (next to
nothing where the index is read in place, storage/db.py ``mapped``).

What physics demands is still honoured, because it is not a matter of taste:

* the plan is sized from the machine's own facts (:func:`facts`), so "every
  core" means every core of whatever computer this runs on;
* the estimate is held under :data:`MEMORY_FRACTION` of the memory
  (:func:`_fit`): running out of memory slows the whole computer, where a
  busy core only shares it;
* a spinning library gets at most :data:`SPINNING_READERS` readers — more
  only makes its head jump between them;
* the orientation survey keeps :data:`SURVEY_BESIDE` cores to run beside the
  scan when the machine can afford it (straighten.py).

A value given at start (``--workers``, ``NINAIVU_SERVER_THREADS``, a number
written into config.json by hand) is kept and shown as such: an explicit
number still wins over the plan, and the plan fills in everything else.

Two halves, as in capacity.py: :func:`plan` is a plain function of the facts,
so each rule is tested on every system; :func:`apply` puts a plan into the
running server.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Any

from ..words import said

log = logging.getLogger(__name__)

GB = 1024 ** 3
MB = 1024 ** 2

#: The share of the memory the plan may use at most. Running out of memory
#: slows the whole computer, where a busy core only shares it; the rest is
#: left to the operating system. The household's figure (24 December 2026), and
#: the one the analysis stops at while it runs (server/pressure.py).
MEMORY_FRACTION = 0.90

#: When a change takes effect.
NOW, NEXT_SCAN, RESTART = "now", "next-scan", "restart"

#: Every knob: its bounds, its unit, and when a change takes effect.
KNOBS: dict[str, dict[str, Any]] = {
    "workers": {
        "label": said("Indexing workers"),
        "help": said("Photographs read and given thumbnails at the same time during a scan."),
        "min": 1, "max": 64, "unit": "", "applies": NEXT_SCAN},
    "compute_threads": {
        "label": said("Analysis threads"),
        "help": said("Processor threads the image model, video conversion and the editing models use."),
        "min": 1, "max": 64, "unit": "", "applies": NOW},
    "server_threads": {
        "label": said("Web threads"),
        "help": said("Pages, photographs and videos served at the same time to the family app and the console."),
        "min": 2, "max": 64, "unit": "", "applies": RESTART},
    "clip_batch_size": {
        "label": said("Image model batch"),
        "help": said("Photographs handed to the image model at once. Larger is faster and uses more memory."),
        "min": 1, "max": 256, "unit": "", "applies": NOW},
    "video_keyframes": {
        "label": said("Moments described per video"),
        "help": said("How many moments of each video the image model looks at. More finds more, and takes longer."),
        "min": 0, "max": 5, "unit": "", "applies": NOW},
    "cloud_parallel": {
        "label": said("Backup uploads at once"),
        "help": said("Files Cloud backup sends to the cloud at the same time."),
        "min": 1, "max": 6, "unit": "", "applies": NOW},
    "db_cache_mb": {
        "label": said("Index cache"),
        "help": said("Memory each connection to the index keeps of it, so that pages are answered without reading the disk."),
        "min": 2, "max": 512, "unit": "MB", "applies": RESTART},
}

#: Knobs that are a setting in Config of the same name.
CONFIG_KNOBS = ("workers", "clip_batch_size", "video_keyframes", "cloud_parallel")

#: Readers of a spinning disk beyond this only make its head jump between them.
SPINNING_READERS = 4

#: Cores kept for the orientation survey running beside the scan: two, the
#: fewest it runs beside the scan with (straighten.room_beside_the_scan).
SURVEY_BESIDE = 2

#: The most photographs the survey judges at once beside the scan.
MAX_SURVEY_BESIDE = 8

#: Rough memory each part takes, for the estimate the console shows. Measured
#: on the fixtures and a Mac mini; an estimate, and said to be one.
BASE_BYTES = 350 * MB
MODEL_BYTES = {"full": 1200 * MB, "basic": 150 * MB}
PER_WORKER_BYTES = 160 * MB          # a 24-megapixel photograph decoded, and its resizes
PER_COMPUTE_BYTES = 40 * MB
PER_BATCH_ITEM_BYTES = {"gpu": 12 * MB, "cpu": 30 * MB}
PER_SERVER_THREAD_BYTES = 8 * MB
PER_MAPPED_CONNECTION_BYTES = 8 * MB  # an index read in place: only its newest pages


def _clamp(value: float, low: int, high: int) -> int:
    return int(max(low, min(high, value)))


# ---------------------------------------------------------------------------
# The machine and its plan
# ---------------------------------------------------------------------------

def facts(cfg: Any, engine: Any = None) -> dict[str, Any]:
    """What the plan is made from, measured on this computer."""
    from . import capacity, tiers                                # noqa: PLC0415
    from ..media import components                               # noqa: PLC0415
    from ..storage import db                                     # noqa: PLC0415

    parts = capacity.machine()
    gpu = capacity.graphics(engine).get("available")
    spinning = None
    for root in list(getattr(cfg, "roots", []) or [])[:4]:
        drive = capacity.storage(root, "library")
        if drive.get("solid_state") is False:
            spinning = True
            break
        if drive.get("solid_state") is True and spinning is None:
            spinning = False
    tier = tiers.chosen(cfg) or tiers.detect(
        parts.get("memory_bytes"), gpu, bool(parts.get("apple_silicon")),
        tiers._model_installed())
    return {
        "cores": int(parts.get("logical_cores") or os.cpu_count() or 1),
        "memory_bytes": parts.get("memory_bytes"),
        "apple_silicon": bool(parts.get("apple_silicon")),
        "board": parts.get("board"),
        "gpu": gpu if gpu in ("cuda", "mps") else None,
        "library_spinning": spinning,
        "index_mapped": db.mapped(cfg.db_path),
        "tier": tier,
        "ai_enabled": bool(getattr(cfg, "ai_enabled", False)),
        "ffmpeg": components.ffmpeg_available(),
    }


def _automatic(machine: dict[str, Any]) -> dict[str, int]:
    """Everything at its best: every logical core, and the memory the machine
    has to give. A graphics processor (or an Apple chip) earns the bigger
    image-model batch."""
    cores = int(machine.get("cores") or 1)
    gpu = bool(machine.get("gpu") or machine.get("apple_silicon"))
    share = max(1, cores)
    values = {"workers": share, "compute_threads": share,
              "server_threads": _clamp(cores * 2, 8, 32),
              "clip_batch_size": 64 if gpu else 32, "cloud_parallel": 6,
              "db_cache_mb": 128}
    if _survey_may_run_beside(machine) and share >= 3 * SURVEY_BESIDE:
        # The survey runs beside the scan here; its readers come out of the
        # same cores, so the scan keeps the rest.
        values["workers"] = share - SURVEY_BESIDE
    # How many moments of a video to describe is the tier's call (tiers.py):
    # it decides what is found, not only how fast.
    if machine.get("tier") == "basic":
        values["video_keyframes"] = 1
        values["clip_batch_size"] = min(values["clip_batch_size"], 4)
    else:
        values["video_keyframes"] = 5
    return values


def _survey_may_run_beside(machine: dict[str, Any]) -> bool:
    """Whether the orientation survey can run beside the scan on this machine:
    a graphics processor, and a library known to be on a solid-state disk
    (what straighten.room_beside_the_scan asks of the running server)."""
    return bool(machine.get("gpu") or machine.get("apple_silicon")) and \
        machine.get("library_spinning") is False


def survey_beside(values: dict[str, int], machine: dict[str, Any]) -> int:
    """Photographs the survey judges at once beside the scan: what the scan's
    workers leave of the machine's cores. Under two, it does not run beside
    the scan at all (0): it holds the scan while it looks."""
    if not _survey_may_run_beside(machine):
        return 0
    cores = int(machine.get("cores") or 1)
    room = cores - int(values["workers"])
    return min(room, MAX_SURVEY_BESIDE) if room >= 2 else 0


def estimate(values: dict[str, int], machine: dict[str, Any],
             survey: int = 0) -> dict[str, Any]:
    """What these numbers are expected to use of the machine, at most: while
    a scan and the analysis are both running, with every cache full, and the
    orientation survey beside them when *survey* readers may run there."""
    cores = int(machine.get("cores") or 1)
    busy = max(int(values["workers"]) + survey, int(values["compute_threads"]))
    on = "gpu" if (machine.get("gpu") or machine.get("apple_silicon")) else "cpu"
    model = MODEL_BYTES.get(machine.get("tier") or "basic", 0) if machine.get("ai_enabled") else 0
    connections = int(values["server_threads"]) + int(values["workers"]) + 2
    cache = int(values["db_cache_mb"]) * MB
    if machine.get("index_mapped"):
        cache = min(cache, PER_MAPPED_CONNECTION_BYTES)
    memory = (BASE_BYTES + model
              + (int(values["workers"]) + survey) * PER_WORKER_BYTES
              + int(values["compute_threads"]) * PER_COMPUTE_BYTES
              + int(values["clip_batch_size"]) * PER_BATCH_ITEM_BYTES[on] * (1 if machine.get("ai_enabled") else 0)
              + int(values["server_threads"]) * PER_SERVER_THREAD_BYTES
              + connections * cache)
    total = machine.get("memory_bytes")
    return {
        "cores": min(busy, cores), "of_cores": cores,
        "cpu_percent": round(100 * min(busy, cores) / cores),
        "memory_bytes": int(memory), "of_memory": total,
        "memory_percent": round(100 * memory / total) if total else None,
        "disk_readers": int(values["workers"]) + survey,
        "uploads": int(values["cloud_parallel"]),
    }


def _fit(values: dict[str, int], machine: dict[str, Any]) -> list[str]:
    """Shrink what is automatic until the estimate is under the machine's
    memory share: the batch first, then the cache, then the workers."""
    total = machine.get("memory_bytes")
    ceiling = MEMORY_FRACTION
    shrunk: list[str] = []
    if not total:
        return shrunk
    while estimate(values, machine, survey_beside(values, machine))["memory_bytes"] \
            > ceiling * total:
        if values["clip_batch_size"] > 4:
            values["clip_batch_size"] //= 2
            name = "clip_batch_size"
        elif values["db_cache_mb"] > 4:
            values["db_cache_mb"] //= 2
            name = "db_cache_mb"
        elif values["workers"] > 1:
            values["workers"] -= 1
            name = "workers"
        elif values["compute_threads"] > 1:
            values["compute_threads"] -= 1
            name = "compute_threads"
        else:
            break
        if name not in shrunk:
            shrunk.append(name)
    return shrunk


def plan(machine: dict[str, Any], overrides: dict[str, Any] | None = None,
         startup: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every knob's value for this machine, where each came from, and what the
    whole is expected to use. A plain function of its arguments.

    *overrides* are numbers set outright (a hand-edited config.json), *startup*
    the values the start command or the environment gave; an override wins over
    a start-up value, which wins over the automatic one.
    """
    overrides, startup = dict(overrides or {}), dict(startup or {})
    auto = _automatic(machine)
    notes: dict[str, tuple[str, dict[str, Any]]] = {}
    if machine.get("library_spinning") and auto["workers"] > SPINNING_READERS:
        auto["workers"] = SPINNING_READERS
        notes["workers"] = (said("at most {count}: the library is on a spinning disk, and more readers only make it slower"),
                            {"count": SPINNING_READERS})
    for name in _fit(auto, machine):
        notes.setdefault(name, (said("lowered to stay within {percent}% of the memory"),
                                {"percent": round(100 * MEMORY_FRACTION)}))

    values, knobs = {}, []
    for name, knob in KNOBS.items():
        source = "auto"
        value = auto[name]
        if name in startup and startup[name] is not None:
            value, source = int(startup[name]), "startup"
        if name in overrides and overrides[name] is not None:
            value, source = int(overrides[name]), "set"
        value = _clamp(value, knob["min"], knob["max"])
        values[name] = value
        note, params = notes.get(name, (None, None))
        knobs.append({"name": name, "label": knob["label"], "help": knob["help"],
                      "min": knob["min"], "max": knob["max"], "unit": knob["unit"],
                      "applies": knob["applies"], "value": value, "auto": auto[name],
                      "source": source, "note": note, "note_params": params})
    survey = survey_beside(values, machine)
    usage = estimate(values, machine, survey)
    usage["survey_beside"] = survey
    usage["ceiling_percent"] = 100
    usage["memory_ceiling_percent"] = round(100 * MEMORY_FRACTION)
    usage["over"] = bool(usage["cpu_percent"] > 100 + 0.5 or (
        usage["memory_percent"] is not None and usage["memory_percent"] > round(100 * MEMORY_FRACTION) + 0.5))
    return {"values": values, "knobs": knobs, "usage": usage,
            "survey_beside": survey}


def clean_overrides(raw: Any) -> dict[str, int]:
    """The overrides kept in config.json, with anything unknown or out of
    bounds dropped — a hand-edited file must not start 500 threads."""
    out: dict[str, int] = {}
    if not isinstance(raw, dict):
        return out
    for name, value in raw.items():
        knob = KNOBS.get(name)
        if knob is None or isinstance(value, bool):
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        out[name] = _clamp(number, knob["min"], knob["max"])
    return out


# ---------------------------------------------------------------------------
# Putting it into the running server
# ---------------------------------------------------------------------------

def _startup_values(cfg: Any) -> dict[str, Any]:
    """What the start command, the environment or config.json named outright,
    taken once at the first apply and kept for every later one."""
    from .config import Config                                   # noqa: PLC0415

    kept = getattr(cfg, "_tuning_startup", None)
    if kept is not None:
        return kept
    shipped = Config()
    chosen = getattr(cfg, "_chosen", set()) or set()
    seeded = getattr(cfg, "_env_seeded", {}) or {}
    tier_filled = getattr(cfg, "_tier_filled", {}) or {}
    out: dict[str, Any] = {}
    for name in CONFIG_KNOBS:
        value = getattr(cfg, name, None)
        if name in chosen:
            out[name] = value
        elif name == "workers":
            if name in seeded or value != shipped.workers:
                out[name] = value
        elif name not in tier_filled and value != getattr(shipped, name):
            out[name] = value
    if os.environ.get("NINAIVU_SERVER_THREADS"):
        out["server_threads"] = cfg.server_threads
    if os.environ.get("NINAIVU_COMPUTE_THREADS", "").strip().isdigit():
        out["compute_threads"] = int(os.environ["NINAIVU_COMPUTE_THREADS"])
    cfg._tuning_startup = out
    return out


def current(cfg: Any, engine: Any = None, machine: dict[str, Any] | None = None) -> dict[str, Any]:
    """The plan for this computer as it stands, with the machine behind it."""
    machine = machine or facts(cfg, engine)
    result = plan(machine, clean_overrides(getattr(cfg, "tuning", {})),
                  _startup_values(cfg))
    result["machine"] = machine
    return result


def apply(cfg: Any, engine: Any = None, services: Any = None,
          machine: dict[str, Any] | None = None) -> dict[str, Any]:
    """Put the plan into the running server. Settings that live in Config are
    set there and marked as filled in (so config.json is not given them: the
    choice stays automatic, and :func:`plan` decides again next start); the
    rest go to the parts that read them. Returns the plan."""
    from ..storage import db                                     # noqa: PLC0415
    from ..utils import resources                                   # noqa: PLC0415

    result = current(cfg, engine, machine)
    values = result["values"]
    filled = dict(getattr(cfg, "_tier_filled", {}) or {})
    startup = _startup_values(cfg)
    for name in CONFIG_KNOBS:
        # The plan has already held every number to its knob's bounds. A
        # number the household chose (config.json, the environment, the start
        # command) still stands — but within those bounds too: left as it was
        # given, "cloud_parallel": 500 started 500 upload threads.
        setattr(cfg, name, values[name])
        seeded = getattr(cfg, "_env_seeded", None)
        if isinstance(seeded, dict) and name in seeded:
            seeded[name] = values[name]         # so save() does not take it for a change
        if name in startup:
            continue                            # the household's own number stands
        filled[name] = values[name]
    cfg._tier_filled = filled
    # Likewise: NINAIVU_SERVER_THREADS=0 gave a web server with no threads,
    # which took every connection and answered none.
    cfg.server_threads = values["server_threads"]
    if getattr(cfg, "_tuning_running", None) is None:
        # What this process started with, for what only a restart changes.
        cfg._tuning_running = {name: values[name] for name, knob in KNOBS.items()
                               if knob["applies"] == RESTART}
    # For straighten.readers_for: how many the survey judges at once beside
    # the scan, within the plan (0: no room, it holds the scan instead).
    cfg._survey_beside = result["survey_beside"]
    resources.tune(compute_threads=values["compute_threads"])
    db.set_cache_mb(values["db_cache_mb"])
    _threads_now(values["compute_threads"])
    cloud = getattr(services, "cloud", None)
    if cloud is not None:
        try:
            cloud.apply_settings()
        except Exception:                                        # noqa: BLE001
            log.debug("the backup did not take the new settings", exc_info=True)
    result["restart_needed"] = restart_needed(cfg, values)
    log.info("tuning: everything at its best — %s",
             ", ".join(f"{k} {v}" for k, v in values.items()))
    return result


def restart_needed(cfg: Any, values: dict[str, int]) -> list[str]:
    """The knobs whose new value waits for a restart."""
    running = getattr(cfg, "_tuning_running", None) or {}
    return [name for name, was in running.items() if values.get(name) != was]


def _threads_now(count: int) -> None:
    """Tell the numerical libraries how many threads they may use: through
    the environment for those not loaded yet, and directly for those that are."""
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                 "OPENCV_FOR_THREADS_NUM"):
        os.environ[name] = str(count)
    torch = sys.modules.get("torch")
    if torch is not None:
        try:
            torch.set_num_threads(count)
        except Exception:                                        # noqa: BLE001
            log.debug("torch kept its thread count", exc_info=True)
    # OpenCV reads its variable once, when it loads, and on macOS not at all,
    # so a loaded OpenCV is told directly (audit C-57).
    cv2 = sys.modules.get("cv2")
    if cv2 is not None and hasattr(cv2, "setNumThreads"):
        try:
            cv2.setNumThreads(count)
        except Exception:                                        # noqa: BLE001
            log.debug("OpenCV kept its thread count", exc_info=True)
