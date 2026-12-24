"""What Ninaivu's AI does, one entry per feature, and what each needs here.

The AI models page used to list models, and another page the software they run
on; whether a feature worked was the reader's to put together from both. Here
each feature says once whether it is ready on this computer, and what is still
owed for it: its model *and* the software, fetched together by one press.

Some of it is part of macOS (reading text, describing photographs, on a recent
Mac speech too) and needs nothing; some models run through Core ML with no
software of their own (``model_catalog.missing_packages`` knows which).
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

from ..words import said
from . import components, model_catalog

#: Memory from which the larger speech model is the one to download.
LARGE_FROM_GB = 24

#: The extra that brings each Python package a model names.
BRINGS = {
    "llama_cpp": "llama_cpp", "sherpa_onnx": "sherpa_onnx",
    "torch": "transformers", "transformers": "transformers",
    "onnxruntime": "onnxruntime", "cv2": "opencv",
}


def _large_memory() -> bool:
    try:
        import psutil                                      # noqa: PLC0415
        return int(psutil.virtual_memory().total) >= LARGE_FROM_GB * 1024 ** 3
    except Exception:                                      # noqa: BLE001 - the smaller one
        return False


def speech_model() -> str:
    """The Whisper this computer uses: the one it has, or the size for it."""
    from ..runtime import speech                           # noqa: PLC0415
    return speech.chosen_model() or ("speech" if _large_memory() else "speech-quick")


def _face_model(cfg: Any) -> str:
    return "faces-arcface" if str(getattr(cfg, "face_model", "") or "").lower() == "arcface" else "faces"


def _mac_reads() -> bool:
    from . import ocr                                      # noqa: PLC0415
    return ocr._vision()                                   # noqa: SLF001


def _mac_describes() -> bool:
    from ..runtime import describer                        # noqa: PLC0415
    return describer.apple()


def _mac_listens() -> bool:
    from ..runtime import speech                           # noqa: PLC0415
    return speech.apple_ready()


def _on(*names: str) -> Callable[[Any], bool]:
    return lambda cfg: all(bool(getattr(cfg, name, False)) for name in names)


#: In the order the page shows them. ``models`` gives the catalogue ids for
#: these settings, ``extras`` software needed besides what the models name,
#: ``built_in`` whether macOS does the job by itself on this computer, and
#: ``on`` whether the household has the feature switched on.
FEATURES: dict[str, dict[str, Any]] = {
    "search": {
        "label": said("Search by description"),
        "what": said("Finds “the beach at sunset”, in photographs and inside videos."),
        "models": lambda cfg: ["siglip2"], "on": _on("ai_enabled"),
    },
    "people": {
        "label": said("People"),
        "what": said("Finds faces and groups the ones that are the same person."),
        "models": lambda cfg: [_face_model(cfg)], "on": _on("faces_enabled"),
    },
    "straighten": {
        "label": said("Straighten"),
        "what": said("Works out which way up a photograph goes."),
        "models": lambda cfg: ["orientation"],
    },
    "words": {
        "label": said("Words in photographs"),
        "what": said("Reads signs, menus and screenshots, so they can be searched."),
        "extras": ["ocr"], "built_in": _mac_reads, "on": _on("ocr_enabled"),
    },
    "descriptions": {
        "label": said("Photo descriptions"),
        "what": said("Writes a sentence about each photograph."),
        "built_in": _mac_describes, "only_built_in": True,
        "cannot": said("Needs Apple Intelligence, which is turned on in System Settings, Apple Intelligence & Siri."),
        "on": _on("ai_runtime", "describe_photos"),
    },
    "voice-stories": {
        "label": said("Voice stories as words"),
        "what": said("Writes down what is said in a voice story, so it can be read and searched."),
        "models": lambda cfg: [speech_model()], "built_in": _mac_listens, "on": _on("ai_runtime"),
    },
    "writing": {
        "label": said("Film chapters and Ask Ninaivu"),
        "what": said("Writes the chapters of a memory film, and answers questions about the library."),
        "models": lambda cfg: ["text-model"], "on": _on("ai_runtime"),
    },
    "photo-talk": {
        "label": said("Talk about this photo"),
        "what": said("Answers questions about the photograph that is open."),
        "models": lambda cfg: ["text-model", "vision-part"], "on": _on("ai_runtime", "photo_talk"),
    },
    "read-english": {
        "label": said("Letters read aloud in English"),
        "what": said("Reads an old letter or recipe card aloud."),
        "models": lambda cfg: ["voice-english"], "on": _on("letters_aloud"),
    },
    "read-tamil": {
        "label": said("Letters read aloud in Tamil"),
        "what": said("Reads an old letter or recipe card aloud. A large download, so Download all leaves it out until it is chosen here."),
        "models": lambda cfg: ["voice-tamil"], "on": _on("letters_aloud"),
    },
    "colour": {
        "label": said("Colour for black-and-white photographs"),
        "what": said("Adds colour to a copy, beside the original."),
        "models": lambda cfg: ["colour"], "on": _on("colour_photos"),
    },
    "remove": {
        "label": said("Remove an object"),
        "what": said("Takes something out of a photograph and fills in what was behind it."),
        "models": lambda cfg: ["lama"],
    },
    "upscale": {
        "label": said("Make a photograph larger"),
        "what": said("Upscale, in the photo studio's Enhance tools."),
        "models": lambda cfg: ["upscale"],
    },
    "restore": {
        "label": said("Restore faces"),
        "what": said("Clears up faces in old or blurred photographs."),
        "models": lambda cfg: ["restore"],
    },
    "skin-hair": {
        "label": said("Skin and hair, more exact"),
        "what": said("Finds skin and hair where colour alone cannot, in the photo studio."),
        "models": lambda cfg: ["faceparse"],
    },
}


def can_fetch(component_id: str) -> bool:
    """Not here yet, not on its way, and installable on this computer."""
    shown = components.describe(component_id)
    return not (shown["installed"] or shown["installing"] or shown["cannot"])


def reader_extras() -> list[str]:
    """The text reader, where macOS does not read text itself."""
    return [] if _mac_reads() else ["ocr"]


def extras_for(model_id: str) -> tuple[list[str], str]:
    """The software still to be installed for this model, and why it cannot
    be on this computer ("" when it can). What is being installed now is
    neither."""
    bring: list[str] = []
    missing = model_catalog.missing_packages(model_id)
    # Search has an extra of its own where Core ML does not run it.
    needs = (["image-model"] if missing and model_id == "siglip2"
             else [BRINGS.get(package) for package in missing])
    # Kept from before an update and too old for this Ninaivu: owed again.
    needs += [extra for package in model_catalog.MODELS[model_id]["requires"]
              if (extra := BRINGS.get(package)) and extra not in needs
              and components.outgrown(extra)]
    for extra in dict.fromkeys(needs):
        if extra is None:
            return [], said("The software it runs on is not available for this computer yet.")
        shown = components.describe(extra)
        if shown["installing"] or shown["installed"]:
            continue
        if shown["cannot"]:
            return [], shown["cannot"]
        bring.append(extra)
    return bring, ""


def owed(feature_id: str, cfg: Any) -> dict[str, Any]:
    """What is still missing for one feature: models and software together."""
    feature = FEATURES[feature_id]
    out: dict[str, Any] = {"models": [], "extras": [], "cannot": "", "bytes": 0}
    if (built_in := feature.get("built_in")) and built_in():
        return out
    if feature.get("only_built_in"):
        return {**out, "cannot": feature["cannot"]}
    for model_id in feature["models"](cfg) if feature.get("models") else ():
        bring, cannot = extras_for(model_id)
        out["cannot"] = out["cannot"] or cannot
        out["extras"] += [e for e in bring if e not in out["extras"]]
        if not model_catalog.installed(model_id):
            out["models"].append(model_id)
    for extra in feature.get("extras", ()):
        shown = components.describe(extra)
        if shown["cannot"] and not shown["installed"]:
            out["cannot"] = out["cannot"] or shown["cannot"]
        elif not shown["installed"] and not shown["installing"]:
            out["extras"].append(extra)
    out["bytes"] = (sum(model_catalog.total_bytes(m) for m in out["models"])
                    + sum(int(components.CATALOGUE[e].get("bytes") or 0) for e in out["extras"]))
    return out


def _software(feature: dict[str, Any], model_ids: list[str]) -> list[str]:
    """Every extra that could be on its way for this feature."""
    named = {BRINGS[p] for m in model_ids for p in model_catalog.MODELS[m]["requires"] if p in BRINGS}
    return sorted(named | set(feature.get("extras", ())))


def describe(feature_id: str, cfg: Any, *, needed_ids: Iterable[str] = (),
             software_waiting: Iterable[str] = (), models_waiting: Iterable[str] = (),
             restart_for: Iterable[str] = ()) -> dict[str, Any]:
    """One feature, as the page shows it. ``state`` is one of ``built_in``,
    ``ready``, ``restart`` (here, used from the next start), ``working``,
    ``failed``, ``missing`` and ``cannot``."""
    feature = FEATURES[feature_id]
    need = owed(feature_id, cfg)
    built_in = bool(feature.get("built_in") and feature["built_in"]())
    model_ids = feature["models"](cfg) if feature.get("models") and not built_in else []
    done = total = 0
    working, error = False, ""
    for model_id in model_ids:
        state = model_catalog.downloads.state(model_id)
        if state.get("status") in ("queued", "downloading"):
            working = True
            done += int(state.get("done_bytes") or 0)
            total += int(state.get("total_bytes") or 0)
        elif model_id in models_waiting:
            working = True
            total += model_catalog.total_bytes(model_id)
        elif state.get("status") == "failed" and model_id in need["models"]:
            error = error or str(state.get("error") or "")
    installing = []
    for extra in _software(feature, model_ids) if not built_in else ():
        state = components.installs.state(extra)
        if state.get("status") == "installing" or extra in software_waiting:
            installing.append(extra)
        elif state.get("status") == "failed" and extra in need["extras"]:
            error = error or str(state.get("error") or "")
    if built_in:
        status = "built_in"
    elif working or installing:
        status = "working"
    elif need["cannot"]:
        status = "cannot"
    elif need["models"] or need["extras"]:
        status = "failed" if error else "missing"
    else:
        status = "restart" if set(model_ids) & set(restart_for) else "ready"
    return {
        "id": feature_id, "label": feature["label"], "what": feature["what"],
        "state": status, "on": bool(feature["on"](cfg)) if feature.get("on") else True,
        "models": model_ids, "owed_models": need["models"], "owed_software": need["extras"],
        "software": [{"id": e, "label": components.CATALOGUE[e]["label"]}
                     for e in dict.fromkeys(need["extras"] + installing)],
        "bytes": need["bytes"], "done_bytes": done, "total_bytes": total,
        "installing": installing, "cannot": need["cannot"], "error": error if status == "failed" else "",
        # Whether Download all brings it.
        "in_all": bool(model_ids) and set(model_ids) <= set(needed_ids),
    }


def describe_all(cfg: Any, **facts: Any) -> list[dict[str, Any]]:
    return [describe(feature_id, cfg, **facts) for feature_id in FEATURES]
