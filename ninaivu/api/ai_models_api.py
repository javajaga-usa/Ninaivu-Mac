"""The AI models tab — console only, never the family port.

Lists the optional models in :mod:`ninaivu.media.model_catalog` and downloads
them on an administrator's request. Downloads run in the background; the tab
polls for progress. What a model runs on comes with it: the page asks for a
feature, and its missing packages (from the fixed list in
:mod:`ninaivu.media.components`, never a name a request carries) and its
models are fetched together (:mod:`ninaivu.media.ai_features`).
"""
from __future__ import annotations

import importlib.util
import logging
import sys
import threading
from typing import Any

from flask import Blueprint, current_app, jsonify

from ..media import ai_features, model_catalog
from ..server import features
from ..server import auth
from ..server.auth import current_user, require_admin
from ..storage import db, resume
from ..words import refusal
from ._body import json_object

ai_models_bp = Blueprint("ai_models", __name__)

#: What to run for each missing package, by the requirements file that has it.
INSTALL_HINTS = {
    "onnxruntime": "pip install -r requirements/requirements-ai-local.txt",
    "torch": "pip install \"torch>=2.0\" --index-url https://download.pytorch.org/whl/cpu",
    "open_clip": "pip install -r requirements/requirements-ai.txt",
    "transformers": "pip install -r requirements/requirements-ai.txt",
    "diffusers": "pip install -r requirements/requirements-ai-editing.txt",
    "accelerate": "pip install -r requirements/requirements-ai-editing.txt",
    "sherpa_onnx": "pip install -r requirements/requirements-speech.txt",
    "llama_cpp": "pip install -r requirements/requirements-text-model.txt",
}


#: Said instead of an install command where the package cannot be installed
#: on this Python: there is no onnxruntime for Python 3.15 yet
#: (microsoft/onnxruntime#33271), so the requirement files leave it out there
#: and its models wait. They come back by themselves once one ships.
NOT_ON_THIS_PYTHON = {
    "onnxruntime": "Waiting for onnxruntime to support Python 3.15; nothing to install yet.",
}


def install_hint(package: str) -> str | None:
    """What the AI models page says to do about a missing *package*."""
    if sys.version_info >= (3, 15) and package in NOT_ON_THIS_PYTHON:
        return NOT_ON_THIS_PYTHON[package]
    return INSTALL_HINTS.get(package)


def _packages() -> dict[str, Any]:
    info: dict[str, Any] = {}
    for name in ("onnxruntime", "torch", "open_clip", "transformers", "diffusers",
                 "accelerate"):
        info[name] = importlib.util.find_spec(name) is not None
    providers: list[str] = []
    if info["onnxruntime"]:
        try:
            import onnxruntime  # noqa: PLC0415
            providers = list(onnxruntime.get_available_providers())
        except Exception:                               # noqa: BLE001 - a broken install
            providers = []
    info["graphics_card"] = "DmlExecutionProvider" in providers
    return info


def _payload() -> dict[str, Any]:
    from .. import ai  # noqa: PLC0415
    engine = ai.get_engine()
    running = getattr(engine, "model_id", "") if engine is not None else ""
    models = []
    for model_id in model_catalog.MODELS:
        entry = model_catalog.describe(model_id)
        entry["install_hints"] = sorted({hint for p in entry["missing_packages"]
                                         if (hint := install_hint(p))})
        models.append(entry)
    cfg = current_app.config["MV_CONFIG"]
    ai_on = bool(cfg.ai_enabled) and (cfg.ai_engine or "auto").lower() in ("auto", "clip") \
        and (cfg.clip_model or "auto") == "auto"
    siglip_ready = ai_on and model_catalog.installed("siglip2") \
        and not model_catalog.missing_packages("siglip2")
    engine_name = str(getattr(engine, "name", "") or "")
    from ..media import ocr as ocr_mod  # noqa: PLC0415
    # The pair the setting names: with ArcFace chosen, YuNet being here says nothing.
    face_pair = "faces-arcface" if (cfg.face_model or "").lower() == "arcface" else "faces"
    faces_ready = model_catalog.installed(face_pair) and not model_catalog.missing_packages(face_pair)
    # An engine started with AI off still answers with a name ("none"); only a
    # real model means videos and photographs are being described.
    search_on = bool(running) and str(running).lower() not in ("none", "off", "loading", "heuristic-v1")
    restart_for_search = siglip_ready and "SigLIP2" not in running
    return {
        "models": models,
        "needed": needed_models(cfg),
        "features": ai_features.describe_all(
            cfg, needed_ids=wanted_models(cfg), software_waiting=software_waiting(),
            models_waiting=models_waiting(), restart_for=["siglip2"] if restart_for_search else []),
        "queued": model_catalog.downloads.queued(),
        "folder": str(model_catalog.models_root()),
        "packages": _packages(),
        "search_model": running,
        # What each of the scan's AI switches needs, and whether it is here.
        # The switches used to sit on another page, saying nothing about the
        # model each one waits for; a switch that is on with nothing behind
        # it looked like a feature that was working.
        "readiness": {
            "faces_enabled": {"ready": faces_ready, "needs": "Finding and grouping faces",
                              "model": face_pair},
            "video_keyframes": {"ready": search_on, "needs": "the AI search engine",
                                "model": "siglip2" if not search_on else ""},
            # The scenes need a model that reads pictures, not any engine.
            "video_moments": {"ready": search_on and bool(getattr(engine, "semantic", False)),
                              "needs": "the AI search engine",
                              "model": "siglip2" if not search_on else ""},
            "ocr_enabled": {"ready": ocr_mod.available(), "needs": "the text reader",
                            "model": ""},
            "place_names": {"ready": True, "needs": "", "model": ""},
        },
        # SigLIP 2 is picked up when the AI engine starts, so a download made
        # while Ninaivu runs needs a restart before search uses it.
        "restart_for_search": restart_for_search,
        # The on-device AI engine (Advanced settings), for the page to say
        # what it does with these models.
        "engine": _engine_state(cfg, engine_name),
    }


def _engine_state(cfg: Any, engine_name: str) -> dict[str, Any]:
    from ..runtime import describer as describer_mod  # noqa: PLC0415
    from ..storage import descriptions                     # noqa: PLC0415
    services = current_app.config.get("MV_SERVICES")
    describer = getattr(services, "describer", None)
    conn = db.connect(cfg.db_path)
    return {
        "enabled": features.on(cfg, "ai_runtime"),
        "search": engine_name,
        "descriptions": {
            "made": descriptions.count(conn),
            "owed": descriptions.count_owed(conn, describer_mod.version()),
            "waits_for": describer_mod.ready() or "",
            "model": describer_mod.model_in_use() or "",
            **({k: v for k, v in describer.status().items()
                if k in ("running", "done", "failed", "message", "per_picture")}
               if describer is not None else {}),
        },
    }


@ai_models_bp.get("/api/admin/ai-models")
@require_admin
def ai_models():
    return jsonify(_payload())


def start_model_download(db_path, model_id: str, *, force: bool = False) -> bool:
    """Download a model, remembered until it is installed or has failed.

    A restart part way through a download of several hundred megabytes used to
    leave the model page saying nothing at all, as though it had never been
    asked for. Start-up carries a remembered download on; files already whole
    on disk are stepped over, so only what was missing is fetched again —
    unless *force*, which is what "Download again" asks for.
    """
    name = f"{MODEL_RESUME_PREFIX}{model_id}"
    resume.want(db.connect(db_path), name,
                {"model_id": model_id, "force": bool(force)})
    started = model_catalog.downloads.start(
        model_id, on_end=lambda _id: resume.done(db.connect(db_path), name),
        force=force)
    if not started and model_catalog.installed(model_id):
        resume.done(db.connect(db_path), name)
    return started


#: How a model download is remembered across a restart (storage/resume.py).
MODEL_RESUME_PREFIX = "model:"


@ai_models_bp.post("/api/admin/ai-models/<model_id>/download")
@require_admin
def download_model(model_id: str):
    """Download, update or fetch again — one route, because they are one job.

    `force` is "Download again": every file is fetched even when one of the
    right size is already there, which is the only way out of a model whose
    file is the right length and the wrong bytes.
    """
    if model_id not in model_catalog.MODELS:
        return jsonify({"error": "No model has that name."}), 404
    force = bool(json_object().get("force"))
    cfg = current_app.config["MV_CONFIG"]
    started = start_model_download(cfg.db_path, model_id, force=force)
    # What it runs on comes with it, unless there is nothing to install.
    install_extras_then_models(cfg.db_path, ai_features.extras_for(model_id)[0], [])
    if started:
        auth.audit(db.connect(cfg.db_path), current_user().id, "ai_model_download",
                   f"{model_id} ({model_catalog.total_bytes(model_id)} bytes)"
                   + (" — asked for again" if force else ""))
    return jsonify({"ok": True, "started": started, **_payload()}), 202 if started else 200


# ---------------------------------------------------------------------------
# "Download all needed models"
# ---------------------------------------------------------------------------

#: The Playground's editing tools: small, and each makes a tool work.
PLAYGROUND = ("lama", "upscale", "restore", "faceparse")

#: Extras that stay out of "Download all" however it is asked: the PyTorch
#: image engine (about 2 GB, and the light engine does the same job).
EXTRAS_LEFT_OUT = ("image-model",)


def wanted_models(cfg: Any) -> list[str]:
    """The models the features that are on use on this computer, one per job,
    whether or not they are here: the gallery's own (faces, straightening),
    search, voice stories, colour, writing and the Playground's tools.

    Of two sizes of one job (Whisper large-v3 or turbo) the one that is here,
    or the one suited to this computer's memory.
    """
    from ..models.faces import engine as faces_mod                   # noqa: PLC0415
    from ..runtime import speech as speech_mod                       # noqa: PLC0415
    wanted: list[str] = ["faces", "orientation"]
    if faces_mod.model_id_for(getattr(cfg, "face_model", "sface")) == faces_mod.ARCFACE_MODEL_ID:
        wanted.append("faces-arcface")
    engine_on = bool(getattr(cfg, "ai_runtime", False))
    if bool(getattr(cfg, "ai_enabled", True)):
        wanted.append("siglip2")
    if engine_on:
        # A Mac that writes speech down itself needs no speech model.
        if not speech_mod.apple_ready():
            wanted.append(ai_features.speech_model())
        if getattr(cfg, "colour_photos", False):
            wanted.append("colour")
        if getattr(cfg, "memory_films", False) or getattr(cfg, "ask_ninaivu", False) \
                or getattr(cfg, "photo_talk", False):
            wanted.append("text-model")
        if getattr(cfg, "photo_talk", False):
            wanted.append("vision-part")
    if getattr(cfg, "letters_aloud", False):
        wanted.append("voice-english")
        # The Tamil voice brings nearly 1 GB of PyTorch with it, so it is
        # downloaded only when somebody asks for it by name; once its voice
        # is here, what it runs on is needed like any other.
        if model_catalog.installed("voice-tamil"):
            wanted.append("voice-tamil")
    wanted += PLAYGROUND
    return [m for m in dict.fromkeys(wanted) if m in model_catalog.MODELS]


def needed_models(cfg: Any) -> dict[str, Any]:
    """What "Download all" fetches: every model of :func:`wanted_models` that
    is neither here nor on its way, and the software they run on (``extras``). ``total_bytes``
    is both together, for the page to say before anything starts.

    A model whose software cannot be installed on this computer is listed
    under ``skipped``, rather than downloaded to sit unused.
    """
    ids: list[str] = []
    skipped: list[dict[str, Any]] = []
    extras: list[str] = []
    on_the_way = set(models_waiting())
    for model_id in wanted_models(cfg):
        missing = model_catalog.missing_packages(model_id)
        bring, cannot = ai_features.extras_for(model_id)
        here = model_catalog.installed(model_id)
        if cannot or set(bring) & set(EXTRAS_LEFT_OUT):
            if not here:
                skipped.append({"id": model_id, "label": model_catalog.MODELS[model_id]["label"],
                                "packages": missing})
            continue
        extras += bring
        state = model_catalog.downloads.state(model_id).get("status")
        if not here and model_id not in on_the_way and state not in ("queued", "downloading"):
            ids.append(model_id)
    size = sum(model_catalog.total_bytes(m) for m in ids)
    chosen = needed_extras(cfg, extras)
    return {"ids": ids, "bytes": size, "skipped": skipped, "extras": chosen,
            "total_bytes": size + chosen["bytes"]}


def needed_extras(cfg: Any, for_models: list[str]) -> dict[str, Any]:
    """The Extras "Download all" brings in: *for_models*, what the wanted
    models run on, then the text reader where macOS does not read text
    itself, and the tools every library is better with (ffmpeg, iPhone
    photos). What is here, being installed, or cannot be installed on this
    computer is left out."""
    from ..media import components                           # noqa: PLC0415
    wanted = list(for_models)
    if getattr(cfg, "ocr_enabled", False):
        wanted += ai_features.reader_extras()
    wanted += [i for i, entry in components.CATALOGUE.items() if not entry.get("for_models")]
    on_the_way = set(software_waiting())
    ids = [i for i in dict.fromkeys(wanted) if i not in on_the_way and ai_features.can_fetch(i)]
    return {"ids": ids, "labels": {i: components.CATALOGUE[i]["label"] for i in ids},
            "bytes": sum(int(components.CATALOGUE[i].get("bytes") or 0) for i in ids)}


#: How the software still to be installed is remembered across a restart.
EXTRAS_RESUME = "model-software"


def install_extras_then_models(db_path, extra_ids: list[str],
                               then: list[str]) -> list[str]:
    """Install *extra_ids* one after another (two pip runs at once would
    fight over one environment), then queue the models of *then* that can
    run now. One whose software failed stays on the page, with the reason,
    rather than being downloaded to sit unused. Returns what was started;
    the rest happens on a thread, and a restart carries it on."""
    from ..media import components                            # noqa: PLC0415
    ids = [i for i in extra_ids if i in components.CATALOGUE]
    then = [m for m in then if m in model_catalog.MODELS]
    if not ids:
        return []
    with _software_lock:
        # Asked for twice (Download all, then one feature): what is already
        # waiting is not installed a second time, only its models added.
        fresh = [i for i in ids if i not in _software_waiting]
        _software_waiting.extend(fresh)
        for model_id in then:
            if model_id not in _models_waiting:
                _models_waiting.append(model_id)
        _remember_software(db_path)
        running = len(_software_waiting) > len(fresh)
    if running:
        return fresh

    def work() -> None:
        import importlib                                      # noqa: PLC0415
        import time                                           # noqa: PLC0415
        while True:
            with _software_lock:
                if not _software_waiting:
                    models = list(_models_waiting)
                    _models_waiting.clear()
                    _remember_software(db_path)
                    break
                component_id = _software_waiting[0]
            try:
                components.install(component_id)
                while components.installs.running(component_id):
                    time.sleep(2)
            except Exception:                                 # noqa: BLE001 - the next one still can
                logging.getLogger(__name__).warning("could not install %s", component_id, exc_info=True)
            with _software_lock:
                _software_waiting.remove(component_id)
                _remember_software(db_path)
        importlib.invalidate_caches()
        features.forget()
        try:
            queue_model_downloads(db_path, [m for m in models if not model_catalog.missing_packages(m)])
        except Exception:                                     # noqa: BLE001 - the models stay on the page
            logging.getLogger(__name__).warning(
                "could not queue the models the new packages unblocked", exc_info=True)

    threading.Thread(target=work, name="ninaivu-download-all-extras", daemon=True).start()
    return fresh


_software_lock = threading.Lock()
#: The software waiting to be installed, the first of them being installed
#: now, and the models that wait for it.
_software_waiting: list[str] = []
_models_waiting: list[str] = []


def software_waiting() -> list[str]:
    with _software_lock:
        return list(_software_waiting)


def models_waiting() -> list[str]:
    with _software_lock:
        return list(_models_waiting)


def _remember_software(db_path) -> None:
    conn = db.connect(db_path)
    if _software_waiting:
        resume.want(conn, EXTRAS_RESUME, {"extras": list(_software_waiting),
                                          "models": list(_models_waiting)})
    else:
        resume.done(conn, EXTRAS_RESUME)


def fetch_together(db_path, model_ids: list[str], extra_ids: list[str]) -> tuple[list[str], list[str]]:
    """Models and the software they run on, in one go: the models that can
    run already are downloaded while the software installs, the rest follow
    it. Returns what was started, models then software."""
    held = [m for m in model_ids if model_catalog.missing_packages(m)] if extra_ids else []
    started = queue_model_downloads(db_path, [m for m in model_ids if m not in held])
    return started + held, install_extras_then_models(db_path, extra_ids, held)


def queue_model_downloads(db_path, model_ids: list[str]) -> list[str]:
    """Download *model_ids* one after another, each remembered across a
    restart from the moment it is asked for (so a restart carries the whole
    list on, not only the one that was downloading)."""
    conn = db.connect(db_path)
    for model_id in model_ids:
        if not model_catalog.installed(model_id):
            resume.want(conn, f"{MODEL_RESUME_PREFIX}{model_id}",
                        {"model_id": model_id, "force": False, "queued": True})
    return model_catalog.downloads.enqueue(
        model_ids, lambda m: start_model_download(db_path, m))


@ai_models_bp.post("/api/admin/ai-models/download-needed")
@require_admin
def download_needed():
    cfg = current_app.config["MV_CONFIG"]
    needed = needed_models(cfg)
    added, extras = fetch_together(cfg.db_path, needed["ids"],
                                   (needed.get("extras") or {}).get("ids", []))
    if added or extras:
        auth.audit(db.connect(cfg.db_path), current_user().id, "ai_model_download",
                   f"all needed: {', '.join(added)} "
                   f"({sum(model_catalog.total_bytes(m) for m in added)} bytes)"
                   + (f"; extras: {', '.join(extras)}" if extras else ""))
    return jsonify({"ok": True, "started": added, "extras_started": extras,
                    **_payload()}), 202 if (added or extras) else 200


@ai_models_bp.post("/api/admin/ai-models/features/<feature_id>/get")
@require_admin
def get_feature(feature_id: str):
    """Everything one feature still needs: its model and what runs it."""
    if feature_id not in ai_features.FEATURES:
        return jsonify({"error": "No feature has that name."}), 404
    cfg = current_app.config["MV_CONFIG"]
    owed = ai_features.owed(feature_id, cfg)
    if owed["cannot"]:
        return jsonify({"error": owed["cannot"]}), 409
    added, extras = fetch_together(cfg.db_path, owed["models"], owed["extras"])
    if added or extras:
        auth.audit(db.connect(cfg.db_path), current_user().id, "ai_model_download",
                   f"{feature_id}: {', '.join(added + extras)}")
    return jsonify({"ok": True, "started": added, "extras_started": extras,
                    **_payload()}), 202 if (added or extras) else 200


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

def _let_go_of(model_id: str) -> None:
    """Whatever has *model_id* loaded lets go of it, so its files can be
    removed (Windows will not remove a file that is open) and the feature it
    served says the model is not here, rather than failing on a missing file.
    Each is best effort: a feature that cannot be told finds out the next
    time it looks, which every one of them does before it runs."""
    features.forget()
    services = current_app.config.get("MV_SERVICES")
    close_hosts = getattr(services, "close_model_host", None)
    if close_hosts is not None:
        try:
            close_hosts()           # voice stories, descriptions, writing, colour, voices
        except Exception:                                   # noqa: BLE001
            current_app.logger.debug("could not stop the model hosts", exc_info=True)
    from ..media import face_parser, onnx_tools   # noqa: PLC0415
    try:
        with onnx_tools._lock:
            for key in [k for k in onnx_tools._sessions if k.split(":")[0] == model_id]:
                onnx_tools._sessions.pop(key, None)
        if model_id == "faceparse":
            face_parser.forget()
    except Exception:                                       # noqa: BLE001
        current_app.logger.debug("could not let go of %s", model_id, exc_info=True)


def search_uses(model_id: str) -> bool:
    """Whether the search engine running now was loaded from *model_id*."""
    from .. import ai  # noqa: PLC0415
    engine = ai.get_engine()
    if engine is None:
        return False
    if model_id == "siglip2":
        return isinstance(engine, ai.ClipEngine) and "SigLIP2" in str(engine.model_id)
    return False


def reload_search(services: Any, cfg: Any) -> None:
    """Load the search engine again, as a restart would: with its model gone
    that is another model or the light engine, which keeps every search
    vector for when the model is back (ai.clip_choice). The gallery's word
    and tag search, browsing and the rest never needed it."""
    from .. import ai  # noqa: PLC0415
    try:
        engine = ai.build_engine(cfg, force=True)
        bound = ai.bind(engine, cfg)
        if services is not None:
            services.engine = bound
            scanner = getattr(services, "scanner", None)
            if scanner is not None:
                scanner.ai = bound
    except Exception:                                       # noqa: BLE001
        import logging  # noqa: PLC0415
        logging.getLogger(__name__).exception("could not load the search engine again")


@ai_models_bp.delete("/api/admin/ai-models/<model_id>")
@require_admin
def delete_model(model_id: str):
    """Remove a model from this computer. Nothing else depends on one: the
    feature it served says it is not installed until it is downloaded again."""
    if model_id not in model_catalog.MODELS:
        return jsonify({"error": "No model has that name."}), 404
    cfg = current_app.config["MV_CONFIG"]
    if model_catalog.downloads.state(model_id).get("status") == "downloading":
        return jsonify({"error": "This model is downloading. Delete it once the download has finished."}), 409
    reload = search_uses(model_id)
    _let_go_of(model_id)
    try:
        outcome = model_catalog.remove(model_id)
        if model_id in model_catalog.ON_CORE_ML:
            from ..runtime import coreml_program                # noqa: PLC0415
            for entry in model_catalog.MODELS[model_id]["files"]:
                coreml_program.forget(model_catalog.file_path(entry))
    except model_catalog.ModelBusy:
        return jsonify({"error": "This model is downloading. Delete it once the download has finished."}), 409
    resume.done(db.connect(cfg.db_path), f"{MODEL_RESUME_PREFIX}{model_id}")
    features.forget()
    if reload:
        threading.Thread(target=reload_search, name="ninaivu-search-reload",
                         args=(current_app.config.get("MV_SERVICES"), cfg), daemon=True).start()
    auth.audit(db.connect(cfg.db_path), current_user().id, "ai_model_delete",
               f"{model_id} ({outcome['freed_bytes']} bytes freed)"
               + (f"; not removed: {', '.join(outcome['failed'])}" if outcome["failed"] else ""))
    if outcome["failed"]:
        return jsonify({**refusal("Some of the files of this model are in use and were not removed: {files}. Stop Ninaivu and delete it again.",
                                  files=", ".join(outcome["failed"])),
                        **_payload()}), 409
    return jsonify({"ok": True, **outcome, "search_reloading": reload, **_payload()})
