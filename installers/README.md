# Builds

How Ninaivu is put on a machine. It ships as one **portable folder** — nothing installed, its own Python and every package inside, and
deleting the folder removes everything it made:

| Download | For |
| --- | --- |
| `Ninaivu-<version>-macos-arm64-portable.zip` | Macs with Apple silicon, macOS 14 (Sonoma) or newer |

| Folder | What it holds |
| --- | --- |
| `macos/` | `build.sh` (→ `Ninaivu.app` in the portable folder, zipped; signed and notarised when the signing secrets are set) `launcher.sh`, the app's launcher, `ninaivu_intents.swift` and `panel/`, its executable with the Control Panel's window, and `ninaivu_widgets.swift`, its desktop widgets. `build.sh --checkout <folder>` makes only the app, for a checkout, with `checkout_launcher.sh` and no Python (`ninaivu/desktop/mac_app.py` runs it) |
| `strip_sources.py` | Run by every build on the Ninaivu and extension wheels: the Python is compiled to bytecode and the source dropped, so no download carries source |
| `caddy/`, `nginx/` | Reverse-proxy examples with HTTPS |

## The Mac folder

The Mac zip holds one folder: `Ninaivu.app`, `README-PORTABLE.txt` and a
hidden `.ninaivu-portable`. Beside that file, the app's launcher
(`macos/launcher.sh`) keeps the index and settings in `data/`, the models in
`data/ai-models`, the Control Panel's files in `data/control` and the logs in
`logs/`; dragged on its own into Applications it keeps to `~/.ninaivu` and
Application Support, as an installed app would — so it also replaces an app
installed from an earlier `.dmg` without losing anything. macOS runs a
downloaded app from a hidden, read-only copy (App Translocation) until it is
told the folder is wanted. The launcher asks the Security framework where
that copy came from (`original_path.py`, with the app's own Python); when it is
a portable folder, it clears the folder's quarantine and opens the app again
from there. When it cannot tell, it refuses to start and says how
(`xattr -dr com.apple.quarantine <folder>`), rather than open an empty
Ninaivu elsewhere. The build zips the folder with `ditto`, which keeps the
bundle's links and signature, and when the secrets are there notarises the
zip and staples the ticket to the app inside.

The download carries its own Python: the CPython build
`python-version.txt` names, from python-build-standalone, checked against
`python-build-standalone.sha256`. It also carries the tools the Mac
would otherwise need installed: ffmpeg and ffprobe (pinned builds,
`tools/bundle_ffmpeg.py`), libheif inside
pillow-heif for iPhone photos, Tk for the Control Panel, OpenSSL inside
`cryptography`, FriBiDi for words written in Tamil in a book, and pip, so the AI models
page can add what it needs. `tools/check_portable.py` checks a built
download end to end.

## Building and releasing

`.github/workflows/release.yml` builds it on a version tag and attaches it
to the GitHub release with a `SHA256SUMS.txt` and a
`*-packages.txt` listing every wheel inside with its SHA-256. A release is
made only from a commit whose tests passed, and never over one already
published (the first job of `release.yml`). It is built from the versions
in `requirements/constraints-tested.txt`.

Signing needs the secrets the workflow lists at the top (a Developer ID certificate and an app-specific
password). Without them the workflow still builds everything,
unsigned, and the release notes say so — Gatekeeper warns about that. `SHA256SUMS.txt` is how to check a download either way
(docs/SECURITY.md).

To build by hand: `bash installers/macos/build.sh` on an Apple-silicon Mac
(needs Xcode's command-line tools and Python 3.15). It prints the checksum and
writes the package list under its `build/` folder.

Until you have one of these, a checkout runs with `python -m ninaivu
<folder>` once its requirements are installed (`sh launcher/start.sh`
sets them up first), and `python -m
ninaivu.desktop.app` opens the Control Panel with its tray icon.

See `docs/operations/production.md` for the full operations guide.
