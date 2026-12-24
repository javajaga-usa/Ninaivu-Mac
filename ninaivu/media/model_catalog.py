"""The optional AI models Ninaivu can fetch, pinned to exact bytes.

A fresh checkout has none of these — they are hundreds of megabytes and each
has its own licence — so they are downloaded on request: from the admin
console's **AI models** tab.

Every file is pinned to a repository revision *and* a SHA-256. A download that
does not match is discarded rather than used: a model is code-adjacent, and a
file that changed upstream is not the file these tools were tested with.
Nothing here runs during a normal request; nothing is fetched unless an
administrator asks.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from ..cloud.tempfiles import create_new
from ..words import said

log = logging.getLogger(__name__)

#: Set by :func:`configure` from the household's settings, which is the only
#: thing that outranks the environment. One value, set once at start-up.
_root: Path | None = None


def configure(path: str | Path | None) -> None:
    """Point every model at *path*, or back at the default when it is empty.

    Called once from ``Services``. The settings win over the environment
    because the environment belongs to whoever started the process and the
    setting belongs to the household — and moving models to another disk is a
    decision about this installation, not about this launch.
    """
    global _root
    _root = Path(path).expanduser() if path else None
    # The software some models run on is kept in the same folder.
    from . import packages                                 # noqa: PLC0415
    packages.activate()


#: Where every AI model lives: the search model, the editing models, the face
#: detector and recogniser, the orientation model. One folder, so that moving
#: Ninaivu to another machine is three things to copy — this, the state folder
#: and the library — rather than a hunt for models tucked into each of them.
#:
#: The project folder by default, for a checkout. An installed copy keeps
#: them in a folder of the person's own instead (see `user_models_dir`): two
#: levels up from this file is then site-packages, the installer's ``pkgs``
#: or the inside of the Mac app, which every upgrade replaces whole, and
#: several gigabytes of models went with it each time.
#: ``NINAIVU_AI_MODELS_DIR`` moves it for one launch (a container volume,
#: another disk); the ``ai_models_dir`` setting moves it for good.
def models_root() -> Path:
    if _root is not None:
        return _root
    configured = os.environ.get("NINAIVU_AI_MODELS_DIR")
    if configured:
        return Path(configured)
    beside = Path(__file__).resolve().parents[2]
    return user_models_dir() if is_installed_copy(beside) else beside / ".ai-models"


def is_installed_copy(folder: Path) -> bool:
    """Whether *folder*, the one the ``ninaivu`` package is in, belongs to an
    installed program rather than a checkout: a Python's site-packages (the
    Linux installer, the Mac app, pip), pynsist's ``pkgs`` (the Windows
    installer), or anything inside an ``.app`` bundle."""
    return (folder.name.lower() in {"site-packages", "dist-packages", "pkgs"}
            or any(part.endswith(".app") for part in folder.parts))


def user_models_dir(platform: str | None = None) -> Path:
    """The models folder of an installed copy: beside the other per-user
    files Ninaivu keeps (ninaivu/desktop/control.py), never inside the
    program."""
    platform = platform or sys.platform
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Ninaivu" / "ai-models"
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "ninaivu" / "ai-models"


HF = "https://huggingface.co/{repo}/resolve/{revision}/{name}"

#: The speech detector both speech models use, one file shared between them.
_SILERO_VAD: dict[str, Any] = {
    "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx",
    "name": "silero_vad.onnx", "folder": "speech", "bytes": 643854,
    "sha256": "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
}

MODELS: dict[str, dict[str, Any]] = {
    # The three Ninaivu used to fetch on its own, from the Faces and Straighten
    # pages, into a folder of their own in the state directory. They are
    # ordinary catalogue entries now, so that one page shows every model, one
    # folder holds every model, and re-downloading a file that is the right
    # size and the wrong bytes is a button rather than a hunt on disk.
    #
    # `essential` marks the ones the gallery's own features need, as opposed
    # to the Playground's: a household that never opens the editor still wants
    # these three.
    "faces": {
        "label": said("Finding and grouping faces"),
        "used_for": said("The People page — finds faces in photographs and works out which of them are the same person."),
        "licence": "Apache-2.0 (OpenCV Zoo)",
        "source": "OpenCV Zoo — YuNet and SFace",
        "runs_on": "CPU",
        "requires": ["cv2"],
        "essential": True,
        "version": 1,
        "files": [
            {"url": ("https://media.githubusercontent.com/media/opencv/opencv_zoo/"
                     "main/models/face_detection_yunet/"
                     "face_detection_yunet_2023mar.onnx"),
             "mirrors": [HF.format(repo="opencv/face_detection_yunet",
                                   revision="3cc26e7f1014a5ee5d74a42acee58bafc9d0a310",
                                   name="face_detection_yunet_2023mar.onnx")],
             "name": "face_detection_yunet_2023mar.onnx", "folder": "",
             "bytes": 232589,
             "sha256": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"},
            {"url": ("https://media.githubusercontent.com/media/opencv/opencv_zoo/"
                     "main/models/face_recognition_sface/"
                     "face_recognition_sface_2021dec.onnx"),
             "mirrors": [HF.format(repo="opencv/face_recognition_sface",
                                   revision="3d7082438a6e4551e840c9b2bb60b71e8da4b524",
                                   name="face_recognition_sface_2021dec.onnx")],
             "name": "face_recognition_sface_2021dec.onnx", "folder": "",
             "bytes": 38696353,
             "sha256": "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"},
        ],
    },
    # InsightFace's pair, for the `face_model` setting. One archive from the
    # project's GitHub release, pinned whole; only the detector and the
    # recogniser are taken out of it (the pack also holds a landmark model,
    # a 3D one and an age-and-gender one, none of which Ninaivu runs).
    "faces-arcface": {
        "label": said("Finding and grouping faces, more accurate (ArcFace)"),
        "used_for": said("The People page with InsightFace's SCRFD detector and ArcFace recogniser instead of YuNet and SFace: better at telling relatives apart and at a child's face over the years. Once downloaded, choose arcface for face_model on the console's Advanced settings page; the next scan looks at every photograph again and names already confirmed are kept."),
        "licence": "InsightFace model zoo - non-commercial research use only; for a household's own library",
        "source": "GitHub deepinsight/insightface release v0.7, buffalo_l (SCRFD-10G and ArcFace ResNet-50, WebFace600K)",
        "runs_on": "Neural Engine",
        "requires": ["cv2"],
        "version": 1,
        "files": [
            {"url": ("https://github.com/deepinsight/insightface/releases/download/"
                     "v0.7/buffalo_l.zip"),
             "name": "buffalo_l.zip", "folder": "buffalo_l",
             "bytes": 288621354,
             "sha256": "80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f",
             "take": {
                 "det_10g.onnx": {"member": "det_10g.onnx", "bytes": 16923827},
                 "w600k_r50.onnx": {"member": "w600k_r50.onnx", "bytes": 174383860},
             }},
        ],
    },
    "orientation": {
        "label": said("Which way up a photograph goes"),
        "used_for": said("Straighten — works out the right way up for scans and photographs whose camera tag is missing."),
        "licence": "MIT",
        "source": "duartebarbosadev/deep-image-orientation-detection v2",
        "runs_on": "CPU",
        "requires": ["cv2"],
        "essential": True,
        "version": 2,
        #: The v1 file, for a household upgrading from it. Removed only once
        #: v2 is on disk: see `clear_superseded`.
        "replaces": ["orientation_efficientnetv2s.onnx"],
        "files": [
            {"url": ("https://github.com/duartebarbosadev/deep-image-orientation-detection"
                     "/releases/download/v2/orientation_model_v2_0.9882.onnx"),
             "name": "orientation_efficientnetv2s_v2.onnx", "folder": "",
             "bytes": 80578424,
             "sha256": "cffe911c1dff47fbfbbd90110aaab9c07134645c460d35b3ae8832079bea91ba"},
        ],
    },
    "lama": {
        "label": said("Object removal (LaMa)"),
        "used_for": said("Remove Object in the Playground — fills the painted area far better than the built-in method."),
        "licence": "Apache-2.0",
        "source": "Hugging Face Carve/LaMa-ONNX",
        "runs_on": said("The graphics processor on a Mac (Metal), otherwise the processor"),
        "requires": ["onnxruntime"],
        "files": [
            {"repo": "Carve/LaMa-ONNX", "revision": "c3c0c9e468934d62e79c329e35d82dd09ff8c444",
             "name": "lama_fp32.onnx", "folder": "onnx", "bytes": 208044816,
             "sha256": "1faef5301d78db7dda502fe59966957ec4b79dd64e16f03ed96913c7a4eb68d6"},
        ],
    },
    "upscale": {
        "label": said("Upscale ×4 (Real-ESRGAN)"),
        "used_for": said("Upscale in the Playground's Enhance tools."),
        "licence": "BSD-3-Clause (Real-ESRGAN); the ONNX conversion's repository states no licence of its own",
        "source": "Hugging Face facefusion/models-3.0.0",
        "runs_on": said("The graphics processor on a Mac (Metal), otherwise the processor"),
        "requires": ["onnxruntime"],
        "files": [
            {"repo": "facefusion/models-3.0.0", "revision": "728b9659bd9691bf32cbf7f61af478d94b7ba81e",
             "name": "real_esrgan_x4_fp16.onnx", "folder": "onnx", "bytes": 36144084,
             "sha256": "223c117884ed92526ba1f89fbc09c663f15786c1049802c1a0ac8895b09a9cbc"},
        ],
    },
    "restore": {
        "label": said("Restore faces (GFPGAN 1.4)"),
        "used_for": said("Restore Faces in the Playground's Enhance tools."),
        "licence": "Apache-2.0 (GFPGAN); the ONNX conversion's repository states no licence of its own",
        "source": "Hugging Face facefusion/models-3.0.0",
        "runs_on": said("The graphics processor on a Mac (Metal), otherwise the processor"),
        "requires": ["onnxruntime"],
        "files": [
            {"repo": "facefusion/models-3.0.0", "revision": "728b9659bd9691bf32cbf7f61af478d94b7ba81e",
             "name": "gfpgan_1.4.onnx", "folder": "onnx", "bytes": 340299087,
             "sha256": "accc4757b26bdb89b32b4d3500d4f79c9dff97c1dd7c7104bf9dcb95e3311385"},
        ],
    },
    # DDColor for black-and-white photographs: "Add colour" in the viewer
    # (colour_photos) and the Playground's Colourise. FaceFusion publishes
    # the ONNX export on GitHub (Hugging Face cannot be reached to pin from
    # where this is built); the file is the one a hand-placed model was
    # always looked for under (media/onnx_tools.py), so either works.
    "colour": {
        "label": said("Colour for black-and-white photographs (DDColor)"),
        "used_for": said("Add colour in the viewer of a black-and-white photograph, kept as a copy beside the original, and Colourise in the Playground. About 1 GB on disk."),
        "licence": "Apache-2.0 (DDColor); FaceFusion's ONNX export, published with its assets",
        "source": "GitHub facefusion/facefusion-assets release models-3.0.0, ddcolor.onnx",
        "runs_on": said("The graphics processor on a Mac (Metal), otherwise the processor"),
        "requires": ["onnxruntime"],
        "files": [
            {"url": ("https://github.com/facefusion/facefusion-assets/releases/download/"
                     "models-3.0.0/ddcolor.onnx"),
             "name": "ddcolor.onnx", "folder": "onnx", "bytes": 980103562,
             "sha256": "dd6156f056d0690891ef35f9ee87176d4d976ab19bbd36e57d18e841e064d797"},
        ],
    },
    "siglip2": {
        "label": said("AI search (SigLIP 2, ViT-B/16)"),
        "used_for": said("Describing photos and finding them by text. Replaces the smaller CLIP model; the library is re-indexed for search after Ninaivu restarts."),
        "licence": "Apache-2.0",
        "source": "Hugging Face timm/ViT-B-16-SigLIP2",
        "runs_on": said("The graphics processor on a Mac (Metal), otherwise the processor"),
        "requires": ["torch", "open_clip", "transformers"],
        "files": [
            {"repo": "timm/ViT-B-16-SigLIP2", "revision": "eee10eff6dd8cabae2d7f379d4e8cfcd352030aa",
             "name": name, "folder": "siglip2", "bytes": size, "sha256": digest}
            for name, size, digest in (
                ("open_clip_config.json", 944,
                 "d0b2ac6d4524cb95287138b9e5fa345211be7242e5da7eb55be894614be33987"),
                ("special_tokens_map.json", 327,
                 "d4671afd8f9b1ccd170443bd5478c0cc40fdbddc9343034caf6984ffd388b2c4"),
                ("tokenizer_config.json", 46382,
                 "513e778583a9ac0b74ae47784216f9d654d5132eee62d777597f5e842701323c"),
                ("tokenizer.json", 34362885,
                 "220c63d496e0c14e63eb656c91e0215e926202e4c74b1f089e09f1920d779b04"),
                ("open_clip_model.safetensors", 1500786832,
                 "d0a51069d2fa6c95b371b3bffd2a2c765c1815004798ee99f075290dbca73041"),
            )
        ],
    },
    # The face-parsing network the Photo Studio's Skin and Hair tools use where
    # colour cannot tell (media/face_parser.py): black hair against a black
    # wall, a face half in shadow. Optional — without it they work as they
    # did. A BiSeNet on a ResNet-34, trained on CelebAMask-HQ's nineteen
    # labels; the project publishes it on GitHub, MIT, as an ONNX export run
    # by OpenCV, so nothing new is installed for it. The file is saved under
    # the name face_parser.py has always looked for.
    "faceparse": {
        "label": said("Skin and hair, more exact (face parsing)"),
        "used_for": said("The Photo Studio's Skin and Hair tools — finds skin and hair where colour alone cannot, such as dark hair against a dark background. Without it they use the built-in method. About 94 MB on disk."),
        "licence": "MIT (yakhyo/face-parsing); trained on CelebAMask-HQ, whose images are for non-commercial research - for a household's own library",
        "source": "GitHub yakhyo/face-parsing release v0.0.2, resnet34.onnx (BiSeNet, ResNet-34)",
        "runs_on": "CPU",
        "requires": ["cv2"],
        "files": [
            {"url": ("https://github.com/yakhyo/face-parsing/releases/download/"
                     "v0.0.2/resnet34.onnx"),
             "name": "face_parsing.onnx", "folder": "faceparse", "bytes": 93632554,
             "sha256": "5b805bba7b5660ab7070b5a381dcf75e5b3e04199f1e9387232a77a00095102e"},
        ],
    },
    # The on-device AI engine's language model (ninaivu/runtime/llm.py),
    # one for everything that writes: the chapters of a memory film now, Ask
    # Ninaivu and the interview mode next. Gemma 3 12B, instruction-tuned and
    # trained for 4-bit use (QAT), as llama.cpp's own project republishes it:
    # one GGUF file, not gated, so it is fetched like any other pinned file.
    # It writes Tamil far better than the small models of its size, and its
    # 7 GB sit comfortably beside the rest on a 48 GB Mac. On 16 GB it runs
    # only with the other models not loaded (admin guide, AI engine). The
    # image half (mmproj) is not taken.
    "text-model": {
        "label": said("Writing (Gemma 3 12B)"),
        "used_for": said("The on-device AI engine's language model: drafts the chapters and titles of a memory film from what is in its photographs, and is what Ask Ninaivu will answer with. Runs on this computer, on the graphics processor of a Mac. About 7.1 GB on disk and 9 GB of memory while it works."),
        "licence": "Gemma Terms of Use (Google): free to use, with Google's use policy; the GGUF by ggml-org",
        "source": "Hugging Face ggml-org/gemma-3-12b-it-qat-GGUF",
        "runs_on": said("The graphics processor on a Mac (Metal), otherwise the processor"),
        "requires": ["llama_cpp"],
        "files": [
            {"repo": "ggml-org/gemma-3-12b-it-qat-GGUF",
             "revision": "05c2df468ad7a0bb1284b3d6fe2bdf495a885567",
             "name": "gemma-3-12b-it-qat-Q4_0.gguf", "folder": "gemma-3-12b",
             "bytes": 7131017792,
             "sha256": "7fffee00e76e4b75dc6f9acca43b991d181f2b9483307564938fd4b391aad364"},
        ],
    },
    # The writing model's own eyes: Gemma 3 12B was trained to look at a
    # picture, and this is the part that turns one into what the language
    # model reads (llama.cpp calls it a multimodal projector). It is used
    # only with the writing model above, from the same repository and
    # revision, so the two always fit; on its own it does nothing.
    "vision-part": {
        "label": said("Seeing photographs (Gemma 3 12B's vision part)"),
        "used_for": said("Lets the writing model look at a photograph, to answer questions about the photograph open in the viewer (Talk about this photo, Advanced settings). Needs the writing model as well. About 850 MB on disk and 1 GB more memory while it works."),
        "licence": "Gemma Terms of Use (Google): free to use, with Google's use policy; the GGUF by ggml-org",
        "source": "Hugging Face ggml-org/gemma-3-12b-it-qat-GGUF",
        "runs_on": said("The graphics processor on a Mac (Metal), otherwise the processor"),
        "requires": ["llama_cpp"],
        "files": [
            {"repo": "ggml-org/gemma-3-12b-it-qat-GGUF",
             "revision": "05c2df468ad7a0bb1284b3d6fe2bdf495a885567",
             "name": "mmproj-model-f16-12B.gguf", "folder": "gemma-3-12b",
             "bytes": 854200864,
             "sha256": "9fad25814f4865abe00f675cf8f78f16572f1d79461272eede0345ebbdbc335c"},
        ],
    },
    # The on-device AI engine's speech models (ninaivu/runtime/speech.py):
    # Whisper exported to ONNX and quantised to 8 bits by the sherpa-onnx
    # project, which publishes them on GitHub as one archive per size. Each
    # archive is pinned like any other file; only the files named in `take`
    # are unpacked from it, and the archive itself is not kept. The speech
    # detector beside them finds where somebody is talking, so silence is not
    # handed to Whisper (which invents words for it) and a long story is cut
    # at pauses rather than mid-word.
    "speech": {
        "label": said("Voice stories as words (Whisper large-v3)"),
        "used_for": said("Writes down what is said in each voice story, in Tamil or English, with an English translation of a Tamil story, so stories can be read and searched. Used by the on-device AI engine (Advanced settings). About 1.8 GB on disk."),
        "licence": "MIT (Whisper; sherpa-onnx's ONNX export, Apache-2.0); Silero VAD MIT",
        "source": "k2-fsa/sherpa-onnx releases — sherpa-onnx-whisper-large-v3, silero_vad",
        "runs_on": "CPU",
        "requires": ["sherpa_onnx"],
        "files": [
            {"url": ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                     "asr-models/sherpa-onnx-whisper-large-v3.tar.bz2"),
             "name": "sherpa-onnx-whisper-large-v3.tar.bz2", "folder": "whisper-large-v3",
             "bytes": 1068482488,
             "sha256": "2d0e134b3b5fc4a0533baf24a0c9d473b629aa47f030af0a165a05f461df7a03",
             "take": {
                 "encoder.int8.onnx": {"member": "sherpa-onnx-whisper-large-v3/large-v3-encoder.int8.onnx",
                                       "bytes": 766671985},
                 "decoder.int8.onnx": {"member": "sherpa-onnx-whisper-large-v3/large-v3-decoder.int8.onnx",
                                       "bytes": 1008265203},
                 "tokens.txt": {"member": "sherpa-onnx-whisper-large-v3/large-v3-tokens.txt",
                                "bytes": 816730},
             }},
            _SILERO_VAD,
        ],
    },
    "speech-quick": {
        "label": said("Voice stories as words, quicker (Whisper turbo)"),
        "used_for": said("Writes down what is said in each voice story, in Tamil or English, several times faster than large-v3 but with no English translation of a Tamil story. Used only when large-v3 is not downloaded. About 1 GB on disk."),
        "licence": "MIT (Whisper; sherpa-onnx's ONNX export, Apache-2.0); Silero VAD MIT",
        "source": "k2-fsa/sherpa-onnx releases — sherpa-onnx-whisper-turbo, silero_vad",
        "runs_on": "CPU",
        "requires": ["sherpa_onnx"],
        "files": [
            {"url": ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                     "asr-models/sherpa-onnx-whisper-turbo.tar.bz2"),
             "name": "sherpa-onnx-whisper-turbo.tar.bz2", "folder": "whisper-turbo",
             "bytes": 563790207,
             "sha256": "b11acbbcd660b44a8e0df33724feb5aaa709cf65668f2823d59f656312544f22",
             "take": {
                 "encoder.int8.onnx": {"member": "sherpa-onnx-whisper-turbo/turbo-encoder.int8.onnx",
                                       "bytes": 674716297},
                 "decoder.int8.onnx": {"member": "sherpa-onnx-whisper-turbo/turbo-decoder.int8.onnx",
                                       "bytes": 361080764},
                 "tokens.txt": {"member": "sherpa-onnx-whisper-turbo/turbo-tokens.txt",
                                "bytes": 816730},
             }},
            _SILERO_VAD,
        ],
    },
    # The Tamil voice that reads a letter aloud: MMS-TTS Tamil as Meta
    # publishes it, a VITS model run by transformers on PyTorch (Extras,
    # "Letters read aloud in Tamil"). It reads Tamil script as it is written
    # (the tokenizer says is_uroman false). The small files are kept in Git,
    # not Git LFS, so they are pinned by their Git blob ids.
    "voice-tamil": {
        "label": said("Letters read aloud in Tamil (MMS voice)"),
        "used_for": said("Reads the words of an old letter or recipe card aloud in a calm Tamil voice, from Read aloud in the viewer. Needs Letters read aloud in Tamil from Extras. About 150 MB on disk."),
        "licence": "CC-BY-NC 4.0 (Meta MMS): non-commercial use, which a household's own library is",
        "source": "Hugging Face facebook/mms-tts-tam",
        "runs_on": "CPU",
        "requires": ["torch", "transformers"],
        "files": [
            {"repo": "facebook/mms-tts-tam",
             "revision": "e9cf59dae34f0f51e3b1842876a658e4516f9fe4",
             "name": name, "folder": "mms-tts-tamil", "bytes": size, **pin}
            for name, size, pin in (
                ("model.safetensors", 145242872,
                 {"sha256": "29357e85c7f86f7725b6ff7bab78d1963899c16c2874da1db3a7d6b90f36b050"}),
                ("config.json", 1641, {"git_sha1": "69725b5f85af638006e978622c47121febff7b24"}),
                ("vocab.json", 721, {"git_sha1": "086e82e37d07432d1329fcf96c2ae6e41b944724"}),
                ("tokenizer_config.json", 287,
                 {"git_sha1": "a4b7a5f84a28bc75511412eaf5d9789a9dc03c0d"}),
                ("special_tokens_map.json", 47,
                 {"git_sha1": "adc92cd790c77e802cc36a365aa53db2f6930785"}),
            )
        ],
    },
    # The voices that read a letter aloud (``letters_aloud``,
    # runtime/voice.py): Meta's MMS text-to-speech, one small model per
    # language, each reading its own script. The voices are the models' own,
    # never anybody in the family's. English is the ONNX export sherpa-onnx
    # publishes on GitHub, run by the package voice stories already use.
    "voice-english": {
        "label": said("Letters read aloud in English (MMS voice)"),
        "used_for": said("Reads the words of an old letter or recipe card aloud in a calm English voice, from Read aloud in the viewer. Also reads the English words in a Tamil letter. About 115 MB on disk."),
        "licence": "CC-BY-NC 4.0 (Meta MMS): non-commercial use, which a household's own library is; sherpa-onnx's ONNX export, Apache-2.0",
        "source": "k2-fsa/sherpa-onnx releases — vits-mms-eng (facebook/mms-tts-eng)",
        "runs_on": "CPU",
        "requires": ["sherpa_onnx"],
        "files": [
            {"url": ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                     "tts-models/vits-mms-eng.tar.bz2"),
             "name": "vits-mms-eng.tar.bz2", "folder": "mms-tts-english",
             "bytes": 107737708,
             "sha256": "8712cb52f71ee00bde27b8c18058d97a794fccf873c4629fbea0de87d31366b4",
             "take": {
                 "model.onnx": {"member": "vits-mms-eng/model.onnx", "bytes": 114016948},
                 "tokens.txt": {"member": "vits-mms-eng/tokens.txt", "bytes": 303},
             }},
        ],
    },
}


def file_path(entry: dict[str, Any]) -> Path:
    return models_root() / entry["folder"] / entry["name"]


def kept_files(entry: dict[str, Any]) -> list[tuple[Path, int]]:
    """What one catalogue entry leaves on disk, each with its size.

    A plain file is itself. An archive (an entry with ``take``) is not kept
    once it is unpacked: what stays is the files taken out of it, each under
    the name ``take`` gives it, in the entry's folder.
    """
    if "take" in entry:
        folder = models_root() / entry["folder"]
        return [(folder / name, int(spec["bytes"])) for name, spec in entry["take"].items()]
    return [(file_path(entry), int(entry["bytes"]))]


def entry_present(entry: dict[str, Any]) -> bool:
    """Every file this entry leaves is on disk at its pinned size."""
    return all(path.is_file() and path.stat().st_size == size
               for path, size in kept_files(entry))


def settings_path() -> Path:
    return models_root() / "settings.json"


def write_settings(path: Path, data: dict[str, Any]) -> None:
    """``settings.json`` written owner-only and renamed into place.

    The file holds the model paths, which are nobody's secret. Until the
    audit of 10 October 2026 the Gemini extension kept the key typed into the
    console here too; it lives in the state folder now (``gemini.json``,
    extensions/gemini), and the extension takes a copy left here out the first
    time it reads one. Every write is still made 0600 from the start: a copy
    of the key may sit here until that first read, and a models folder on a
    shared disk deserves no less for the paths either. Created under a
    temporary name, exclusively (a leftover or a planted link at that name is
    removed rather than reused), then renamed over the real one, so there is
    no moment it is half-written. On Windows the mode is ignored and the
    folder's own permissions decide, as they always have.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".tmp")
    with create_new(partial) as handle:
        handle.write(json.dumps(data, indent=2).encode("utf-8"))
    os.replace(partial, path)


#: What ``settings.json`` names a model by that Ninaivu no longer has, and the
#: folder it was downloaded to: background removal (RMBG-1.4, which macOS does
#: itself now) and the MagicBrush picture editor.
RETIRED_SETTINGS = {"segmentation_model": "rmbg-1.4", "image_model": "magicbrush"}


def drop_retired_settings() -> list[str]:
    """Take out of ``settings.json`` what points at a model Ninaivu no longer
    has. Run on every start. ``image_model`` may also name a checkpoint the
    household put there by hand (docs/local-ai-editing.md): only the one the
    catalogue used to fetch is taken out. Returns the settings it dropped.
    """
    target = settings_path()
    try:
        current = json.loads(target.read_text()) if target.is_file() else {}
    except (OSError, ValueError):
        return []
    if not isinstance(current, dict):
        return []
    root = models_root()
    dropped = []
    for name, folder in RETIRED_SETTINGS.items():
        stored = str(current.get(name) or "")
        if folder in re.split(r"[\\/]", stored) and (
                Path(stored).is_relative_to(root / folder) or not Path(stored).exists()):
            dropped.append(name)
    if dropped:
        for name in dropped:
            current.pop(name)
        write_settings(target, current)
    return dropped


def installed(model_id: str) -> bool:
    """Every file present at its expected size. (Checksums are checked on download.)"""
    return all(entry_present(f) for f in MODELS[model_id]["files"])


def total_bytes(model_id: str) -> int:
    return sum(f["bytes"] for f in MODELS[model_id]["files"])


#: The models a Mac also runs without their packages, written again as Core ML
#: programs (runtime/coreml_program.py; SigLIP 2, which is not an ONNX file,
#: runtime/siglip.py).
ON_CORE_ML = frozenset({"lama", "upscale", "restore", "colour", "siglip2"})
CORE_ML_REPLACES = frozenset({"onnxruntime", "torch", "open_clip", "transformers"})


def packages_not_here(model_id: str) -> list[str]:
    """The Python packages the model names that are not installed, whether or
    not this computer has another way to run it."""
    import importlib.util
    return [name for name in MODELS[model_id]["requires"] if importlib.util.find_spec(name) is None]


def missing_packages(model_id: str) -> list[str]:
    """The packages that keep the model from running on this computer."""
    missing = packages_not_here(model_id)
    if missing and model_id in ON_CORE_ML:
        from ..runtime import coreml_program                       # noqa: PLC0415
        if coreml_program.ready():
            # Core ML stands in for the package that would run the model.
            missing = [name for name in missing if name not in CORE_ML_REPLACES]
    return missing


# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------

class ChecksumMismatch(ValueError):
    pass


class CutShort(Exception):
    """A download ended before the file's pinned size: the connection, not
    the file."""


def _dropped(exc: BaseException) -> bool:
    """Whether a download failed because the connection did (dropped, reset,
    timed out, cut short, or the server busy for a moment), which carrying on
    can mend; not a file that is not there, a refusal, or the disk."""
    import http.client                                              # noqa: PLC0415
    import socket                                                   # noqa: PLC0415
    if isinstance(exc, CutShort):
        return True
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code in (408, 429)
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, (ConnectionError, TimeoutError, socket.timeout))
    return isinstance(exc, (ConnectionError, TimeoutError, socket.timeout,
                            http.client.IncompleteRead))


#: How many times a download that is cut short is carried on before it is
#: given up. Six models fetched at once over a home connection that dropped
#: for a moment all failed together ("Broken pipe"), and three more were
#: reported as not matching their checksum, when they were only short.
DOWNLOAD_TRIES = 5


def _hasher(entry: dict[str, Any]) -> tuple[Any, str]:
    """The hash a download is checked with, and the value it must come to.

    A SHA-256 wherever one is published. A small file a Hugging Face
    repository keeps in Git rather than Git LFS has none listed, only its Git
    blob id, which is a SHA-1 over a ``blob <size>\\0`` header and the bytes;
    the header is fed first here, so the same comparison serves.
    """
    if entry.get("sha256"):
        return hashlib.sha256(), str(entry["sha256"])
    digest = hashlib.sha1(usedforsecurity=True)
    digest.update(b"blob %d\0" % int(entry["bytes"]))
    return digest, str(entry["git_sha1"])


#: A partial download not written to for this long was cut off (a restart,
#: a crash): nothing will finish it, and Gemma's left up to 7 GB each time.
PARTIAL_STALE_SECONDS = 3600


#: Left free on the disk after a model is downloaded.
KEEP_FREE_BYTES = 1024 ** 3


def _clear_partials(folder: Path, base: str, now: float | None = None) -> int:
    """Delete this file's own partial downloads left behind (audit C-17).
    Only names :func:`download_file` makes, and only ones not written to for
    :data:`PARTIAL_STALE_SECONDS`, so a download running beside this one is
    left alone. Returns how many went."""
    import glob                                           # noqa: PLC0415
    import time                                           # noqa: PLC0415
    now = time.time() if now is None else now
    gone = 0
    for leftover in folder.glob(f".{glob.escape(base)}.*.part"):
        try:
            if now - leftover.stat().st_mtime > PARTIAL_STALE_SECONDS:
                leftover.unlink()
                gone += 1
        except OSError:
            continue
    if gone:
        log.info("removed %d partial download(s) of %s left from before", gone, base)
    return gone


class KeptCuttingShort(OSError):
    """A download that was cut short every time it was carried on."""


def _source_failed(exc: BaseException) -> bool:
    """Whether a download failed because of where it came from, so the same
    file somewhere else may do: the host unreachable or refusing, something
    in between answering for it, the bytes not the pinned ones. Not the disk,
    which every source would fail at alike."""
    import http.client                                              # noqa: PLC0415
    import socket                                                   # noqa: PLC0415
    import ssl                                                      # noqa: PLC0415
    return isinstance(exc, (urllib.error.URLError, http.client.HTTPException,
                            ssl.SSLError, socket.gaierror, ConnectionError,
                            TimeoutError, socket.timeout, CutShort, KeptCuttingShort,
                            ChecksumMismatch))


def _host(url: str) -> str:
    import urllib.parse                                             # noqa: PLC0415
    return urllib.parse.urlsplit(url).hostname or url


def _fetch_into(entry: dict[str, Any], url: str, output: Any,
                on_bytes: Callable[[int], None] | None,
                opener: Callable[..., Any]) -> tuple[Any, str]:
    """Write *url* into *output* from the start, carrying on where the
    connection drops; return the hash of what was written and the value it
    must come to."""
    digest, pinned = _hasher(entry)
    expected = int(entry.get("bytes") or 0)
    written = 0
    tries = 0
    while True:
        headers = {"User-Agent": "Ninaivu model setup"}
        if written:
            # Carry on from where the connection dropped, rather than
            # fetch gigabytes again.
            headers["Range"] = f"bytes={written}-"
        request = urllib.request.Request(url, headers=headers)
        try:
            with opener(request, timeout=60) as response:
                if written and getattr(response, "status", 206) != 206:
                    # The server sent the whole file again: start over.
                    output.seek(0)
                    output.truncate()
                    digest, pinned = _hasher(entry)
                    if on_bytes:
                        on_bytes(-written)
                    written = 0
                while chunk := response.read(1 << 20):
                    written += len(chunk)
                    if expected and written > expected:
                        # More than the pinned size can never match:
                        # stop now rather than fill the disk first
                        # (audit C-34).
                        raise ChecksumMismatch(f"{entry['name']} was larger than "
                                               f"its pinned size; it was discarded")
                    output.write(chunk)
                    digest.update(chunk)
                    if on_bytes:
                        on_bytes(len(chunk))
            if expected and written < expected:
                # A connection closed early ends the read quietly. It
                # was reported as a checksum mismatch, as though the
                # file were wrong, when it was only short.
                raise CutShort(f"{written:,} of {expected:,} bytes")
            return digest, pinned
        except (OSError, CutShort) as exc:
            if not _dropped(exc):
                raise                    # missing, refused, the disk: not the line
            tries += 1
            if tries >= DOWNLOAD_TRIES:
                raise KeptCuttingShort(f"the download of {Path(entry['name']).name} kept "
                                       f"being cut short ({exc}); check the connection "
                                       f"and try again") from exc
            log.info("download of %s cut short (%s); carrying on in %ds",
                     entry["name"], exc, min(30, 2 ** tries))
            time.sleep(min(30, 2 ** tries))


def download_file(entry: dict[str, Any], on_bytes: Callable[[int], None] | None = None,
                  opener: Callable[..., Any] = urllib.request.urlopen) -> Path:
    """Fetch one pinned file; publish it only if its SHA-256 matches.

    For an archive (an entry with ``take``), what is published is the files
    taken out of it (:func:`_unpack`), and the folder they are in is returned.
    """
    target = file_path(entry)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Most models are a repository and a revision; the ones Ninaivu has always
    # fetched itself — the face detector, the recogniser, the orientation
    # model — are a plain pinned URL. Both are a name, a size and a checksum,
    # which is all the rest of this cares about.
    #
    # `mirrors` are the same bytes somewhere else, tried in turn when a source
    # cannot be reached or sends something else. A home network's web filter
    # answered GitHub's media host with a plain-text redirect to its warning
    # page, so the face models failed with "wrong version number" on every
    # try, while Hugging Face, which OpenCV publishes the same files to, was
    # reachable. The checksum is what makes any source acceptable.
    urls = [entry.get("url") or HF.format(
        repo=entry["repo"], revision=entry["revision"], name=entry["name"])]
    urls += list(entry.get("mirrors") or ())
    _clear_partials(target.parent, Path(entry["name"]).name)
    expected = int(entry.get("bytes") or 0)
    # The download and, for an archive, what is taken out of it, side by side,
    # with room left over: the writing model is 7.1 GB (audit C-34).
    needed = expected + sum(int(spec.get("bytes") or 0)
                            for spec in (entry.get("take") or {}).values()) + KEEP_FREE_BYTES
    if expected and shutil.disk_usage(target.parent).free < needed:
        raise OSError("There is not enough free space for this model. Free some space and try again.")
    pending = None
    try:
        # The basename, not the whole `name`: that field is a path inside the
        # repository, and every model with its files in subfolders — the
        # editing model keeps all of them there — turned it into a prefix with
        # a separator in it, which is not a filename any platform will make.
        with tempfile.NamedTemporaryFile(dir=target.parent,
                                         prefix=f".{Path(entry['name']).name}.",
                                         suffix=".part", delete=False) as output:
            pending = Path(output.name)
            for place, url in enumerate(urls):
                if output.tell():
                    # What the last source sent is no use: start again.
                    if on_bytes:
                        on_bytes(-output.tell())
                    output.seek(0)
                    output.truncate()
                try:
                    digest, pinned = _fetch_into(entry, url, output, on_bytes, opener)
                    if digest.hexdigest() != pinned:
                        raise ChecksumMismatch(f"{entry['name']} did not match its pinned "
                                               f"checksum; it was discarded")
                    break
                except (OSError, ValueError, CutShort) as exc:
                    if place == len(urls) - 1 or not _source_failed(exc):
                        raise
                    log.warning("could not download %s from %s (%s); trying %s",
                                entry["name"], _host(url), exc, _host(urls[place + 1]))
        if "take" in entry:
            _unpack(entry, pending)
            return target.parent
        os.replace(pending, target)
        pending = None
        return target
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _unpack(entry: dict[str, Any], archive: Path) -> None:
    """Take the files ``take`` names out of a verified archive, and nothing else.

    Only after the archive's own checksum matched. Each member is read by the
    name pinned here and written under the local name pinned here, so nothing
    in the archive decides where anything is written; a member that is
    missing, or not the size it was pinned at, fails the download rather than
    leaving a model that loads and misbehaves. Each file is written under a
    temporary name and renamed into place, so a stop half way leaves no file
    that looks whole.
    """
    folder = models_root() / entry["folder"]
    with _opened_archive(entry, archive) as members:
        for name, spec in entry["take"].items():
            source = members(spec["member"], int(spec["bytes"]))
            target = folder / name
            partial = target.with_name(f".{name}.part")
            try:
                with source, open(partial, "wb") as output:
                    while chunk := source.read(1 << 20):
                        output.write(chunk)
                os.replace(partial, target)
            finally:
                partial.unlink(missing_ok=True)


@contextlib.contextmanager
def _opened_archive(entry: dict[str, Any], archive: Path):
    """A tar (any compression) or a zip, as one ``members(name, size)`` that
    gives a readable file object for the pinned member, or refuses it."""
    import tarfile                                              # noqa: PLC0415
    import zipfile                                              # noqa: PLC0415

    name = str(entry["name"])
    if name.lower().endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle:
            def members(member: str, size: int):
                try:
                    info = bundle.getinfo(member)
                except KeyError:
                    raise ChecksumMismatch(f"{member} is not in {name}") from None
                if info.is_dir() or info.file_size != size:
                    raise ChecksumMismatch(f"{member} in {name} is not the pinned file")
                return bundle.open(info)
            yield members
        return
    with tarfile.open(archive, "r:*") as bundle:
        def members(member: str, size: int):
            try:
                info = bundle.getmember(member)
            except KeyError:
                raise ChecksumMismatch(f"{member} is not in {name}") from None
            if not info.isfile() or info.size != size:
                raise ChecksumMismatch(f"{member} in {name} is not the pinned file")
            source = bundle.extractfile(info)
            if source is None:
                raise ChecksumMismatch(f"{member} in {name} cannot be read")
            return source
        yield members


class Downloads:
    """At most one download per model at a time, with progress the console polls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, dict[str, Any]] = {}
        #: Models waiting their turn after "Download all needed models", one
        #: at a time so the first is usable soon rather than all at the end.
        self._queue: list[str] = []
        self._queue_worker: threading.Thread | None = None
        #: Told whenever a download ends, so the queue moves on at once.
        self._ended = threading.Condition(self._lock)

    def state(self, model_id: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._state.get(model_id, {}))

    def active(self) -> dict[str, dict[str, Any]]:
        """Every model downloading right now, for the activity strip."""
        with self._lock:
            return {model_id: dict(state)
                    for model_id, state in self._state.items()
                    if state.get("status") == "downloading"}

    def start(self, model_id: str, opener: Callable[..., Any] = urllib.request.urlopen,
              on_done: Callable[[str], None] | None = None,
              on_end: Callable[[str], None] | None = None,
              force: bool = False) -> bool:
        """Begin in the background. False if it is already downloading.

        *on_done* hears about an installed model; *on_end* about any ending,
        installed or failed — not about the process stopping part way.

        *force* fetches every file again even when one of the right size is
        already there. That is what "Download again" means: a model that
        loads but behaves oddly is usually a file that is the right length
        and the wrong bytes, and the only way out was deleting it by hand.
        """
        if model_id not in MODELS:
            raise KeyError(model_id)
        with self._lock:
            if self._state.get(model_id, {}).get("status") == "downloading":
                return False
            if model_id in self._queue:
                self._queue.remove(model_id)            # asked for on its own: now
            if installed(model_id) and not force:
                if self._state.get(model_id, {}).get("status") == "queued":
                    self._state.pop(model_id, None)
                return False
            self._state[model_id] = {"status": "downloading", "done_bytes": 0,
                                     "total_bytes": total_bytes(model_id), "error": "",
                                     "started_at": time.time()}

        def progress(count: int) -> None:
            with self._lock:
                self._state[model_id]["done_bytes"] += count

        def run() -> None:
            try:
                for entry in MODELS[model_id]["files"]:
                    if not force and entry_present(entry):
                        progress(entry["bytes"])
                        continue
                    download_file(entry, progress, opener)
                clear_superseded(model_id)
                outcome = {"status": "installed", "error": ""}
                if on_done:
                    on_done(model_id)
            except Exception as error:                  # noqa: BLE001 - reported to the console
                log.warning("could not download %s: %s", model_id, error)
                outcome = {"status": "failed", "error": str(error)[:300]}
            with self._lock:
                self._state[model_id].update(outcome, finished_at=time.time())
                self._ended.notify_all()
            if on_end:
                try:
                    on_end(model_id)
                except Exception:                           # noqa: BLE001
                    pass

        threading.Thread(target=run, name=f"model-download-{model_id}", daemon=True).start()
        return True


    def queued(self) -> list[str]:
        with self._lock:
            return list(self._queue)

    def enqueue(self, model_ids: list[str], start: Callable[[str], Any]) -> list[str]:
        """Download *model_ids* one after another, in the background.

        *start* begins one download (``ai_models_api.start_model_download``,
        which also remembers it across a restart). Models already installed,
        downloading or waiting are stepped over. Returns the ones added.
        """
        added = []
        with self._lock:
            for model_id in model_ids:
                if model_id not in MODELS or model_id in self._queue:
                    continue
                if self._state.get(model_id, {}).get("status") == "downloading":
                    continue
                if installed(model_id):
                    continue
                self._queue.append(model_id)
                self._state[model_id] = {"status": "queued", "done_bytes": 0,
                                         "total_bytes": total_bytes(model_id), "error": ""}
                added.append(model_id)
            if self._queue and not (self._queue_worker and self._queue_worker.is_alive()):
                self._queue_worker = threading.Thread(
                    target=self._work_through, args=(start,), name="model-download-queue",
                    daemon=True)
                self._queue_worker.start()
        return added

    def _work_through(self, start: Callable[[str], Any]) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._queue_worker = None
                    return
                model_id = self._queue.pop(0)
                if self._state.get(model_id, {}).get("status") != "queued":
                    continue                             # removed, or started on its own
            try:
                start(model_id)
            except Exception as error:                   # noqa: BLE001 - reported to the console
                log.warning("could not start the download of %s: %s", model_id, error)
                with self._lock:
                    self._state[model_id] = {"status": "failed", "error": str(error)[:300]}
                continue
            with self._lock:
                if self._state.get(model_id, {}).get("status") == "queued":
                    self._state.pop(model_id, None)      # nothing was owed after all
                while self._state.get(model_id, {}).get("status") == "downloading":
                    self._ended.wait(5.0)

    def cancel(self, model_id: str) -> bool:
        """Take a waiting model out of the queue, and forget how its last
        download went. False while it is downloading: that cannot be stopped
        half way without leaving a partial file to clear up."""
        with self._lock:
            if self._state.get(model_id, {}).get("status") == "downloading":
                return False
            if model_id in self._queue:
                self._queue.remove(model_id)
            self._state.pop(model_id, None)
            return True


downloads = Downloads()


# ---------------------------------------------------------------------------
# Removing
#
# Every model is optional, so removing one must leave Ninaivu as it was
# before it was downloaded: browsing, importing, the viewer, backups and the
# light search all work without any of them. What removing has to be careful
# about is the files models share (the speech detector both Whisper sizes
# use) and the settings that point the editing code at a file.
# ---------------------------------------------------------------------------

class ModelBusy(RuntimeError):
    """The model is downloading; it can be removed once that has ended."""


def _all_paths(model_id: str) -> list[Path]:
    """Every file this model can leave on disk: what it keeps, any archive it
    was unpacked from, and the previous version's files."""
    paths: list[Path] = []
    for entry in MODELS[model_id]["files"]:
        paths += [path for path, _ in kept_files(entry)]
        if "take" in entry:
            paths.append(file_path(entry))
    paths += superseded(model_id)
    return paths


def _kept_by_others(model_id: str) -> set[Path]:
    """Files of *model_id* that another installed or downloading model needs."""
    busy = {m for m, state in downloads.active().items()}
    mine = set(_all_paths(model_id))
    others: set[Path] = set()
    for other in MODELS:
        if other == model_id or not (other in busy or installed(other)):
            continue
        others |= mine & {path for entry in MODELS[other]["files"]
                          for path, _ in kept_files(entry)}
    return others


def removable_bytes(model_id: str) -> int:
    """How much removing *model_id* would free, now."""
    shared = _kept_by_others(model_id)
    total = 0
    for path in set(_all_paths(model_id)) - shared:
        try:
            total += path.stat().st_size if path.is_file() else 0
        except OSError:
            continue
    return total


def remove(model_id: str) -> dict[str, Any]:
    """Delete *model_id*'s files from this computer.

    Files another installed model also uses stay. The settings that pointed
    the editing code at the model are taken out, so its tool says it is not
    installed rather than failing on a missing file. Empty folders it leaves
    are removed; the models folder itself is not. Raises :class:`ModelBusy`
    while it downloads. Files that will not go (in use on Windows) are named
    under ``"failed"`` and the rest are still removed.
    """
    if model_id not in MODELS:
        raise KeyError(model_id)
    if not downloads.cancel(model_id):
        raise ModelBusy(model_id)
    root = models_root().resolve()
    shared = _kept_by_others(model_id)
    removed: list[str] = []
    failed: list[str] = []
    freed = 0
    folders: set[Path] = set()
    for path in dict.fromkeys(_all_paths(model_id)):
        folders.add(path.parent)
        if path in shared or not path.is_file():
            continue
        try:
            size = path.stat().st_size
            path.unlink()
            removed.append(path.name)
            freed += size
        except OSError as exc:
            log.warning("could not remove %s: %s", path, exc)
            failed.append(path.name)
    # A download stopped half way leaves partial files beside the model's.
    for entry in MODELS[model_id]["files"]:
        folder = file_path(entry).parent
        if folder.is_dir() and not any(path in shared for path, _ in kept_files(entry)):
            _clear_partials(folder, Path(entry["name"]).name, now=float("inf"))
    # The model's own folders, deepest first, while they are empty.
    for folder in sorted(folders, key=lambda f: len(f.parts), reverse=True):
        current = folder
        while True:
            try:
                resolved = current.resolve()
            except OSError:
                break
            if resolved == root or root not in resolved.parents:
                break
            try:
                current.rmdir()
            except OSError:
                break                                    # not empty, or not there
            current = current.parent
    if removed:
        log.info("removed the %s model: %s", model_id, ", ".join(removed))
    return {"removed": removed, "failed": failed, "kept_shared": sorted(p.name for p in shared),
            "freed_bytes": freed}


# ---------------------------------------------------------------------------
# Versions
#
# A model is pinned by checksum, so a newer one is a *new set of files* rather
# than the same names fetched again — and `installed` already checks that
# every file the catalogue names is present at its pinned size. So a model
# that reports itself installed is, by definition, at the catalogue's version;
# there is nothing to record and nothing to compare.
#
# What that leaves is the previous version's files, still on disk and still
# the right size, and in the case of the orientation model still the one being
# loaded. `replaces` names them: their presence beside a model that is *not*
# installed is what makes this an update rather than a first download, and
# they are removed once the new files are safely in place.
# ---------------------------------------------------------------------------

def version_of(model_id: str) -> int:
    return int(MODELS[model_id].get("version", 1))


def superseded(model_id: str) -> list[Path]:
    """Files an older version of this model left behind, that are still there."""
    root = models_root()
    return [path for name in MODELS[model_id].get("replaces", ())
            if (path := root / name).is_file()]


def update_available(model_id: str) -> bool:
    """Is this a newer version of something the household already had?

    Deliberately not a recorded version number. The first cut of this wrote
    the installed version into settings.json and assumed 1 for anything
    installed before that existed — which offered every household an 80 MB
    "update" to the orientation model they already had.
    """
    return not installed(model_id) and bool(superseded(model_id))


def clear_superseded(model_id: str) -> list[str]:
    """Remove the previous version's files. Only ever after a good install."""
    if not installed(model_id):
        return []
    gone = []
    for path in superseded(model_id):
        try:
            path.unlink()
            gone.append(path.name)
        except OSError as exc:
            log.warning("could not remove the superseded %s: %s", path.name, exc)
    if gone:
        log.info("removed the previous %s: %s", model_id, ", ".join(gone))
    return gone


def describe(model_id: str) -> dict[str, Any]:
    model = MODELS[model_id]
    return {
        "id": model_id, "label": model["label"], "used_for": model["used_for"],
        "licence": model["licence"], "source": model["source"], "runs_on": model["runs_on"],
        "bytes": total_bytes(model_id), "installed": installed(model_id),
        "missing_packages": missing_packages(model_id),
        "download": downloads.state(model_id),
        "essential": bool(model.get("essential")),
        "version": version_of(model_id),
        # Installed means every pinned file is there at its pinned size, so an
        # installed model is at the catalogue's version by definition.
        "installed_version": version_of(model_id) if installed(model_id) else 0,
        "update_available": update_available(model_id),
        # What "Delete" would free: also a model only partly downloaded, or
        # an older version's files, which are on disk without it being
        # installed.
        "on_disk_bytes": removable_bytes(model_id),
    }
