"""Tuning: Ninaivu's numbers sized to the machine it runs on — everything at
its best. The Spectrum edition has one machine and no profile to choose: the
plan is made from the machine's own facts, held under its memory, and a
number set outright (config.json, the environment, the start command) still
wins over the plan."""

import pytest

from ninaivu.server import tuning
from ninaivu.server.config import Config

GB = 1024 ** 3

PI = {"cores": 4, "memory_bytes": 8 * GB, "board": "Raspberry Pi 4 Model B Rev 1.4",
      "gpu": None, "apple_silicon": False, "library_spinning": True, "tier": "basic",
      "ai_enabled": True}
LAPTOP = {"cores": 4, "memory_bytes": 8 * GB, "board": None, "gpu": None,
          "apple_silicon": False, "library_spinning": None, "tier": "basic",
          "ai_enabled": True}
MAC_MINI = {"cores": 10, "memory_bytes": 16 * GB, "board": None, "gpu": "mps",
            "apple_silicon": True, "library_spinning": False, "tier": "full",
            "ai_enabled": True}
WORKSTATION = {"cores": 24, "memory_bytes": 64 * GB, "board": None, "gpu": "cuda",
               "apple_silicon": False, "library_spinning": False, "tier": "full",
               "ai_enabled": True}


@pytest.fixture(autouse=True)
def _no_numbers_from_the_environment(monkeypatch):
    for name in ("NINAIVU_RESOURCE_MODE", "NINAIVU_SERVER_THREADS", "NINAIVU_COMPUTE_THREADS",
                 "NINAIVU_WORKERS", "NINAIVU_HARDWARE_TIER"):
        monkeypatch.delenv(name, raising=False)


# -- every logical core, held to the machine's memory ----------------------------

@pytest.mark.parametrize("machine,workers,survey", [
    (PI, 4, 0),            # no graphics processor: the survey holds the scan
    (LAPTOP, 4, 0),
    ({**LAPTOP, "cores": 2}, 2, 0),
    (MAC_MINI, 8, 2),      # two cores kept for the survey beside the scan
    (WORKSTATION, 22, 2),
])
def test_the_plan_uses_every_logical_core(machine, workers, survey):
    plan = tuning.plan(machine)
    assert plan["values"]["compute_threads"] == machine["cores"]
    assert plan["values"]["workers"] == workers
    assert plan["survey_beside"] == survey
    usage = plan["usage"]
    assert usage["ceiling_percent"] == 100 and usage["memory_ceiling_percent"] == 95
    assert usage["cpu_percent"] == 100
    assert usage["memory_percent"] <= 95
    assert not usage["over"]


@pytest.mark.parametrize("cores,workers,survey", [
    (18, 16, 2),    # the 18-core MacBook Pro: all 18 cores busy
    (14, 12, 2),
    (12, 10, 2),
    (10, 8, 2),     # the Mac mini
    (6, 4, 2),      # the fewest cores the survey runs beside with
    (4, 4, 0),      # too small to run the survey beside the scan: it holds it
    (2, 2, 0),
])
def test_the_survey_beside_the_scan_gets_what_the_workers_leave(cores, workers, survey):
    """With a graphics processor and a solid-state library the survey runs
    beside the scan; its readers come out of the same cores."""
    plan = tuning.plan({**MAC_MINI, "cores": cores, "memory_bytes": 32 * GB})
    assert plan["values"]["workers"] == workers
    assert plan["values"]["compute_threads"] == cores
    assert plan["survey_beside"] == survey
    assert plan["usage"]["cores"] == cores


def test_a_spinning_disk_is_not_read_by_more_than_four():
    plan = tuning.plan({**WORKSTATION, "library_spinning": True})
    knob = next(k for k in plan["knobs"] if k["name"] == "workers")
    assert knob["value"] == tuning.SPINNING_READERS
    assert "spinning disk" in knob["note"]


def test_a_spinning_library_holds_the_scan_and_the_survey():
    """The survey beside the scan needs a solid-state library to be known;
    on a spinning one it holds the scan instead."""
    plan = tuning.plan({**MAC_MINI, "library_spinning": True})
    assert plan["values"]["workers"] == tuning.SPINNING_READERS
    assert plan["survey_beside"] == 0


def test_a_small_memory_shrinks_the_batch_first():
    tight = {**WORKSTATION, "memory_bytes": 4 * GB}
    plan = tuning.plan(tight)
    assert plan["usage"]["memory_percent"] <= 95
    batch = next(k for k in plan["knobs"] if k["name"] == "clip_batch_size")
    assert batch["value"] < 64 and batch["note"]


# -- who decides each number ----------------------------------------------------

def test_an_administrators_number_wins_and_says_so():
    plan = tuning.plan(MAC_MINI, overrides={"workers": 3}, startup={"workers": 5})
    knob = next(k for k in plan["knobs"] if k["name"] == "workers")
    assert (knob["value"], knob["source"], knob["auto"]) == (3, "set", 8)


def test_a_start_up_number_stands_over_the_automatic_one():
    plan = tuning.plan(MAC_MINI, startup={"server_threads": 24})
    knob = next(k for k in plan["knobs"] if k["name"] == "server_threads")
    assert (knob["value"], knob["source"]) == (24, "startup")


def test_numbers_past_what_the_machine_should_run_are_flagged_not_refused():
    plan = tuning.plan(PI, overrides={"workers": 64, "compute_threads": 64})
    assert plan["usage"]["cpu_percent"] == 100
    assert plan["usage"]["memory_percent"] > 95
    assert plan["usage"]["over"]


def test_a_hand_edited_file_cannot_start_five_hundred_threads():
    assert tuning.clean_overrides({"workers": 500, "nonsense": 3, "db_cache_mb": "x",
                                   "server_threads": True}) == {"workers": 64}
    assert tuning.clean_overrides(["workers"]) == {}


# -- the running server ---------------------------------------------------------

def test_apply_sets_the_numbers_without_making_them_the_households(tmp_path):
    cfg = Config(state_dir=tmp_path)
    cfg._chosen = set()
    tuning.apply(cfg, machine=dict(PI))
    assert cfg.workers == 4 and cfg.clip_batch_size == 4
    cfg.save()
    saved = (tmp_path / "config.json").read_text(encoding="utf-8")
    assert '"workers"' not in saved and '"clip_batch_size"' not in saved


def test_a_number_in_config_json_is_kept(tmp_path):
    cfg = Config(state_dir=tmp_path)
    cfg.clip_batch_size = 2
    cfg._chosen = {"clip_batch_size"}
    result = tuning.apply(cfg, machine=dict(MAC_MINI))
    assert cfg.clip_batch_size == 2
    assert next(k for k in result["knobs"] if k["name"] == "clip_batch_size")["source"] == "startup"


def test_an_override_reaches_the_parts_that_read_it(tmp_path):
    from ninaivu.storage import db
    from ninaivu.utils import resources

    cfg = Config(state_dir=tmp_path)
    cfg._chosen = set()
    cfg.tuning = {"compute_threads": 3, "db_cache_mb": 24, "workers": 5}
    try:
        tuning.apply(cfg, machine=dict(MAC_MINI))
        assert resources.compute_threads() == 3
        assert db.CACHE_MB == 24
        assert cfg.workers == 5
    finally:
        resources._TUNED.clear()
        db.set_cache_mb(16)


def test_a_restart_is_asked_for_only_by_what_needs_one(tmp_path):
    cfg = Config(state_dir=tmp_path)
    cfg._chosen = set()
    first = tuning.apply(cfg, machine=dict(MAC_MINI))
    assert first["restart_needed"] == []
    cfg.tuning = {"workers": 3}
    assert tuning.apply(cfg, machine=dict(MAC_MINI))["restart_needed"] == []
    cfg.tuning = {"server_threads": 30}
    assert tuning.apply(cfg, machine=dict(MAC_MINI))["restart_needed"] == ["server_threads"]


# -- the console --------------------------------------------------------------------

def test_the_console_has_no_tuning_page_to_choose():
    """Everything at its best: there is no profile to pick, so the page that
    picked it is gone — the Server page watches the machine instead."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "ninaivu"
    text = (root / "templates" / "admin.html").read_text(encoding="utf-8")
    assert 'data-tab="tuning"' not in text and 'data-panel="tuning"' not in text
    assert not (root / "static" / "js" / "tuning.js").exists()
    from js_sources import console as console_js
    assert "TuningPanel" not in console_js()


def test_the_tuning_endpoint_is_gone(as_admin, anon, as_family):
    assert as_admin.get("/api/admin/tuning").status_code == 404
    assert as_admin.post("/api/admin/tuning", json={}).status_code == 404
    assert anon.get("/api/admin/tuning").status_code == 404
    assert as_family.get("/api/admin/tuning").status_code == 404
