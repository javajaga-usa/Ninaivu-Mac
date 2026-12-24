# Ninaivu-Mac — design for Mugil

This document describes Ninaivu-Mac so that Mugil, the Apple-native
private cloud on the same Mac Studio, can be designed to sit beside it
without either one getting in the other's way. It covers what Ninaivu-Mac is,
how it is built, where it keeps things, which ports and paths it owns, how it
uses Apple's on-device AI, and its look. The last section says how the two
fit together.

**A note on the name.** Older Ninaivu code had a feature also called
"Mugil": a second computer (a "Secondary") that kept the originals for the
main one. Ninaivu-Mac no longer has that feature, and the console page that was
called "Mugil" (the Google Drive copy) is now called "Cloud backup". "Mugil" below always means the new
private-cloud project.

## 1. What Ninaivu-Mac is

Ninaivu-Mac is a family photo and video library that runs on one Mac
Studio (Apple M5 Max, 36 GB, macOS 27.3). It is the Mac-only edition of
Ninaivu.

- **One machine.** No second computer, no Docker, no Windows or Linux build.
- **English only.**
- **Python 3.15** (a `.venv`), with Flask serving two web apps.
- **Apple frameworks** for on-device AI: Vision and Foundation Models, through
  a small Swift helper compiled on first use.
- **Originals stay where they are.** Ninaivu-Mac indexes library folders in
  place, and never moves or rewrites an original without being asked.

It is for a household: everyone browses, searches and shares the family's
photographs from a browser, and one administrator looks after it from a
separate console.

## 2. Processes and ports

| What | Default | Setting | Who reaches it |
|---|---|---|---|
| Family app (gallery, search, sharing) | port **80**, or **443** once HTTPS is on | `port`, `NINAIVU_PORT` | The household's browsers, `http://ninaivu.local` |
| Admin console | port **3000** | `admin_port`, `NINAIVU_ADMIN_PORT`; bind with `admin_host` | The administrator |
| Phone inbox (WebDAV for sync apps) | path **`/dav`** on the family app | — | Phones signed in with a phone key |
| TV album (DLNA media server) | port **8200**, off by default | `tv_album`, `tv_port` | A smart TV on the home network |
| TV album's slideshow (`/tv`) | the family app's port; with HTTPS on, port **80** (or 8080) while a TV album is chosen | `tv_album` | A TV's web browser on the home network |

- HTTPS is a switch on the console's Server page (`https`). A new install
  starts on HTTP. Turning HTTPS on moves the family app from 80 to 443
  (`server/https_choice.py`), so **443 belongs to Ninaivu-Mac too**.
- Ninaivu-Mac listens on every address (`0.0.0.0`), not only on loopback.
- **Names on the network.** Ninaivu-Mac advertises `ninaivu.local` and
  `ninaivu-admin.local` over Bonjour (the console is also served on port 80
  under the `-admin` name). It watches for another device claiming them.
- **Tailscale.** With `tailnet_https` on (the default), Ninaivu-Mac answers the
  Mac's own Tailscale name (`<mac>.<tailnet>.ts.net`) with the certificate
  `tailscale cert` gives it. It does not use Tailscale Serve.
- **Cookies.** `ninaivu_session` (family app) and `ninaivu_admin_session`
  (console): host-only, `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` under
  HTTPS.
- **Only this Mac and Tailscale** (`tailscale_only`, off by default): when it
  is on, every request except `/healthz` and `/readyz` must come from this Mac,
  from a Tailscale address (100.64.0.0/10 or fd7a:115c:a1e0::/48), or from one
  of the Mac's own addresses. A request through Tailscale Funnel is refused.
- `/healthz` and `/readyz` answer on both ports for health checks.

**For Mugil: do not use 80, 443, 3000 or 8200**, and do not claim
`ninaivu.local` or `ninaivu-admin.local`. Port 8443 is free.

## 3. Architecture

```mermaid
flowchart TD
    B["Browsers on the home network or Tailscale"] -->|":80 family app"| FA
    A["Administrator's browser"] -->|":3000 console"| CON
    P["Phones (sync app, WebDAV)"] -->|":80 /dav"| FA
    subgraph Mac["Mac Studio"]
      FA["Family app (Flask)"] --> SV["Services"]
      CON["Admin console (Flask)"] --> SV
      SV --> DB["SQLite index (WAL)"]
      SV --> JE["Job engine and worker pool"]
      SV --> SUP["Supervisor and keepers"]
      JE --> SW["Swift helper: Vision, Foundation Models"]
      JE --> TH["Thumbnails, previews, video"]
      SUP --> CP["Copies: second disk, off-site, Google Drive"]
      SV --> LIB["Library folders (originals)"]
    end
    CP -->|"encrypted"| S3["S3-compatible bucket or folder away from home"]
    CP --> GD["Google Drive"]
    CP --> SD["Second disk"]
```

- **Services** (`ninaivu/__init__.py`) builds everything once: the settings,
  the index, the job engine, the keepers and both Flask apps.
- **Keepers** are long-running background tasks on a **Supervisor**
  (`server/supervisor.py`): the scanner, thumbnails, the copies, the backup
  drill, the best-shot picker and others. A keeper that fails is restarted
  with a back-off; one that keeps failing is reported, not hidden.
- **The job engine** (`engine/`) runs per-photo work (thumbnails, text reading,
  descriptions, faces) on a bounded pool. Background work runs at macOS's
  *utility* QoS (`utils/qos.py`), so browsing stays quick while it runs.
- **Pressure and quiet** (`server/pressure.py`, `server/quiet.py`): background
  work slows down when the Mac is busy, warm or short of memory, and while
  someone is browsing.

### Source layout

```text
ninaivu/
├── __init__.py         Services, app factory, keepers
├── __main__.py         `python -m ninaivu` and its commands
├── api/                Family app and console APIs (Flask blueprints)
├── server/             Settings, sign-in, routes, safety checks, supervisor
├── storage/            SQLite index, scanning, fingerprints, backups, moves
├── engine/             Job engine, worker pool, per-photo work
├── media/              Thumbnails, previews, video, best-shot
├── runtime/            Swift helper for Apple frameworks (apple_helper.swift, apple.py)
├── copies/             One contract for every copy, the ledger, health, the drill
├── cloud/              Off-site encrypted copy (S3 or folder) and Google Drive
├── features/           Family features: albums, stories, festivals, films, …
├── static/             JavaScript modules, CSS, icons
└── templates/          index.html (family app), admin.html (console)
```

## 4. Storage

| What | Where | Notes |
|---|---|---|
| **Originals** | The library folders (`roots`) the administrator chooses | Read in place. Ninaivu-Mac adds files here only when asked: imports, phone backups, saved edits. |
| **State folder** | `~/.ninaivu` (`NINAIVU_STATE_DIR` overrides it; so does `XDG_DATA_HOME`, as `$XDG_DATA_HOME/ninaivu`) | Mode 0700. Holds everything below. |
| Index | `index.db` in the state folder | SQLite in WAL mode. One writer at a time. |
| Settings | `config.json` | Unknown keys are ignored, so an old file always loads. |
| Thumbnails and previews | `thumbs/` and caches in the state folder | Rebuilt from the originals if lost. |
| Swift helper build | `~/Library/Caches/Ninaivu/apple/<hash>/` | Rebuilt when the source changes. |
| Models converted to Core ML | `~/Library/Caches/Ninaivu/coreml/` | Made from the downloaded ONNX models; made again when either changes. |
| Widget pictures | `~/Library/Application Support/Ninaivu/Widgets/` | Small copies of up to twelve photographs everybody may see. The only folder the widgets may read. |
| Index backups | `backup_dir` | Copies of the index, not of the photographs. |

### The index

The main tables are `assets` (one row per file: root, relative path, size,
times, kind, EXIF, text read, description, `looks` score), `content_fingerprints`
(BLAKE3 of each file's bytes), `faces` and `people_clusters`, `albums` and
`album_items`, `shares`, `embeddings`, `recycled` (the bin), `scan_runs` and
`copies` (the ledger, section 6).

- A photograph is identified by its **fingerprint**, not its path. A file
  moved to another folder is the same photograph.
- **A scan that cannot reach a folder deletes nothing.** An unplugged or
  unreachable library folder shows as offline; its rows stay.
- Changes are seen through FSEvents where the disk keeps a journal, and by a
  periodic rescan otherwise.

### Library folders on a network share

Ninaivu-Mac can index a folder on an SMB mount, and it checks names against SMB
rules (`storage/fit.py`). Two things to know:

1. **Changes made by other SMB clients are not seen by FSEvents.** They are
   found at the next rescan.
2. When Ninaivu-Mac looks for a library that has moved, it **never** picks a
   folder on a network share by itself, because a network share is where
   copies live, and a copy carries the same library id as the library.

## 5. Apple's on-device AI

Ninaivu-Mac calls Apple frameworks through one Swift helper
(`runtime/apple_helper.swift`). Python starts it once, then sends it one JSON
request per line on standard input and reads one JSON answer per line.

| Request | Framework | Used for |
|---|---|---|
| `hello` | — | What this Mac can do (Vision, Foundation Models, availability) |
| `text` | Vision `RecognizeTextRequest` | Reading the text in a photo, for search |
| `looks` | Vision `CalculateImageAestheticsScoresRequest` | Picking the best shot in a burst or a stack |
| `describe` | Foundation Models `LanguageModelSession` | A one-line description of a photo, for search |

**Faces on the Neural Engine.** With `face_model` set to `arcface`, SCRFD and
ArcFace (downloaded as ONNX) are converted to Core ML in Python
(`runtime/coreml_net.py`) and run by the helper.

**Photo repair on the graphics chip.** Object removal, upscaling, face
restoring and colourising (downloaded as ONNX too) are written as Core ML
programs in 32-bit floats (`runtime/coreml_program.py`). They run in a helper
process of their own, which ends after ten idle minutes to give the memory back.

- Everything stays on the Mac. Nothing is sent to a cloud model.
- If the Foundation Model is not ready (Apple Intelligence off, model still
  downloading), descriptions wait. Search by name, date, place, text and faces
  keeps working.
### Other Swift programs

| Program | Source | What it does |
|---|---|---|
| App executable | `installers/macos/ninaivu_intents.swift` | Siri and Shortcuts, Spotlight, Apple Photos, notifications (`--notify`), and the `ninaivu://` links (`family`, `console`, `photo/12`, `search?q=…`) that widgets and Spotlight results open |
| Control Panel | `installers/macos/panel/` | The window, the menu bar icon and the menus, in the app executable. Talks to `ninaivu/desktop/bridge.py` in JSON lines over a pipe |
| Desktop widgets | `installers/macos/ninaivu_widgets.swift` | *On this day* and *Is everything safe?*. Sandboxed; reads only what `runtime/widgets.py` writes |
| iPhone camera window | `runtime/print_camera.swift` | Continuity Camera for **Scan old prints**. Compiled when first wanted, opened only for a browser on this Mac |

- `NINAIVU_APPLE_AI=0` turns the helper off (the tests do this).
- The helper runs at utility QoS, one request at a time.

## 6. Copies and backup

Ninaivu-Mac keeps the household's photographs in more than one place. Every kind
of copy follows one contract (`copies/__init__.py`):

| Copy | Kind | Encrypted | Engine |
|---|---|---|---|
| **Second disk** | `folder` | No (it stays in the house) | `storage/mirror.py` |
| **Off-site copy** | `s3` or `folder` | Yes, always | `cloud/offsite.py` |
| **Google Drive** | `drive` | Yes, unless turned off (`cloud_encrypt`); off is reported as a problem | `cloud/service.py` |

- **The ledger** (`copies/ledger.py`) records, per photograph fingerprint and
  per copy, whether it was uploaded and when it was verified.
- **Copy health** (`copies/health.py`) says, per copy, what is still owed and
  roughly how long that will take, and marks evidence older than 90 days
  as *unknown* rather than good.
- **The backup drill** (`copies/drill.py`) restores a few files from each copy
  into a scratch folder and compares their fingerprints with the library's.
- The off-site copy's secret key is kept in the state folder and shown once to
  be written down. Without it the copy cannot be read.

## 7. APIs

Both apps are Flask. Routes are grouped in blueprints; `server/routes.py` holds
the manifest that says who may call each one, and a test fails if a route is
missing from it. `static/js/api.js` is generated from that manifest.

| Group | Prefix | Examples |
|---|---|---|
| Sign-in | `/api/auth/…` | `setup` (first administrator), `login`, `logout`, `profiles`, `enter` (a profile with its PIN) |
| Gallery and search | `/api/assets?q=…`, `/api/thumb/<id>`, `/api/thumbs/pack`, `/api/file/<id>` | Pages of photographs with search and filters in the query, thumbnails, originals with range requests |
| Albums and shares | `/api/albums`, `/api/shares` | Albums, share links with expiry |
| People and places | `/api/faces`, `/api/people`, `/api/geo` | Faces, named people, the map |
| Copies | `/api/mirror`, `/api/offsite`, `/api/cloud` | The second disk, the off-site copy, Google Drive |
| Phone inbox | `/dav/…` | WebDAV `PROPFIND`, `PUT`, `MOVE` with a phone key |
| Console | `/api/admin/…` (port 3000) | Settings, jobs, users, drives, server |
| Health | `/healthz`, `/readyz` | Liveness and readiness |

- **Sign-in** is a session cookie (HTTP-only, SameSite). Each person has an
  account; an administrator may also set a PIN profile.
- **Every read is limited by who is asking** (`api/api.py` `_viewer`): a
  person sees what they may see, never more because of a request parameter.
- **The phone inbox** takes photographs, video and audio only. A phone key can
  add files and do nothing else.
- There is **no public API for other apps** today. A link into the family app
  (an album, a photograph) is the supported way for another app to point at a
  photograph.

## 8. Look and feel

The look is `static/css/mac-edition.css`, applied when the page's
`<html>` has `data-edition="mac"`. It sits on top of the shared tokens in
`static/css/style.css`.

### Colour

Six Apple system hues, used together only on a few signature elements (the
wordmark, the line under the top bar, the start-up bar):

| Token | Value |
|---|---|
| `--spec-pink` | `#ff375f` |
| `--spec-orange` | `#ff9f0a` |
| `--spec-yellow` | `#ffd60a` |
| `--spec-green` | `#30d158` |
| `--spec-blue` | `#0a84ff` |
| `--spec-purple` | `#bf5af2` |

Everything else uses two accents, blue into purple:

| Token | Light | Dark |
|---|---|---|
| `--bg` | `#f3f4f8` | `#0b0d12` |
| `--bg-elev` | `#fbfbfd` | `#12141b` |
| `--surface` | `#ffffff` | `#161923` |
| `--surface-2` | `#eef0f6` | `#1f2330` |
| `--border` | `#dcdfe8` | `#2a2f40` |
| `--text` | `#14161d` | `#eceff7` |
| `--text-2` | `#565e70` | `#a6adc0` |
| `--text-3` | `#646c80` | `#8b93a8` |
| `--accent` | `#0a6ffe` | `#409cff` |
| `--accent-2` | `#a55bf5` | `#da8fff` |

- Light, dark and "follow the system" all work. The explicit choice wins.
- The dark look never uses pure white.
- The focus ring is two rings: blue at 35% then purple at 16%.

### Geometry and type

| Token | Value |
|---|---|
| Spacing | 4 px steps: `--sp-1` 4, `--sp-2` 8, `--sp-3` 12, `--sp-4` 16, `--sp-5` 20, `--sp-6` 24, `--sp-8` 32 (half steps 2 and 6) |
| Corners | `--r-sm` 6, `--r-md` 10 (controls), `--r-lg` 16 (cards, menus), `--r-xl` 22 (dialogs), `--r-pill` 999 |
| Bars | `--topbar-h` 52 px, `--sidebar-w` 268 px |
| Type | `--font`: Inter, then the Apple system font; `--mono`: SF Mono, Menlo |
| Motion | `--dur-1` 0.12 s, `--dur-2` 0.18 s, `--dur-3` 0.26 s; `--ease-out`, `--ease-spring` |
| Glass | `--spec-glass` (the elevated colour at 72%, 66% in dark) with `blur(28px) saturate(1.7)` |

Rules the tests hold the look to:

- The top bar is solid, never see-through.
- Buttons are flat: no outer glow or drop shadow. An inset highlight is fine.
- Every motion is inside `prefers-reduced-motion: no-preference`.
- At phone width (390 px) nothing scrolls sideways and the console's bar
  stays at the top.

## 9. How Ninaivu-Mac and Mugil fit together

They fit well as **two apps with separate jobs on the same Mac**: Mugil is the
household's file cloud over the Linux SMB share, and Ninaivu-Mac is its photo
library. They should not both become photo libraries.

### Recommended split

| Area | Ninaivu-Mac | Mugil |
|---|---|---|
| Photographs and family video | Owns it: gallery, faces, albums, stories, sharing | Shows the files as files; its Photos view links into Ninaivu-Mac |
| Documents, music, everything else | — | Owns it |
| Originals | Library folders on the Mac's own disks | Linux SMB share stays authoritative |
| AI | Vision text reading, best shot, photo descriptions | Vision OCR for documents, optional Foundation Models search |

### Storage: the second copy on the Linux share

The household wants **both cloud backup and a second copy**. The simplest fit:

1. Mount the Linux share on the Mac through Finder (`smb://…`), as Mugil does.
2. In Ninaivu-Mac's console, point the **second disk** copy (`mirror_dir`) at a
   folder on that mount, for example `Ninaivu-copy/`. Ninaivu-Mac writes and reads
   back every file there, and the ledger marks it verified.
3. Keep Ninaivu-Mac's **off-site copy** going to an S3-compatible bucket (or
   Google Drive), encrypted. That is the cloud backup.

Mugil should then **exclude** that folder from its write paths and treat it as
read-only, so nobody edits the copy through Mugil by mistake. Mugil can still
list it and show its size in storage analytics.

If the household would rather keep the **originals** on the Linux share, that
also works: add the share's photo folder as a Ninaivu-Mac library folder. The
cost is that Ninaivu-Mac does not hear about changes made through other SMB
clients until its next rescan, and browsing is only as fast as the network.

### Ports and addresses

- Ninaivu-Mac: 80 (family), 443 (family, once HTTPS is on), 3000 (console),
  8200 (TV, if on). Mugil should use 8443.
- With Tailscale, turn on Ninaivu-Mac's "only this Mac and Tailscale" and give
  Mugil the same rule, so neither answers the internet.
- On the home network Mugil can have its own Bonjour name. **Over Tailscale
  it cannot**: the Mac has one ts.net name, which Ninaivu-Mac already answers.
  Mugil on that same name at 8443 is fine as long as its cookie names differ
  (cookies are not kept apart by port). Ninaivu-Mac's cookies will reach Mugil
  on that name; Mugil must ignore them and never log them.
- No shared sign-in today.

### Apple AI on one Mac

Both apps will call Vision and Foundation Models on the same chip. To keep
the Mac responsive:

- Run background AI at **utility QoS** in both (Ninaivu-Mac already does).
- Mugil should **skip OCR and AI on Ninaivu-Mac's folders** (the library folders
  and the second copy). Ninaivu-Mac has already read the text in those photos.
- One Foundation Models session at a time per app. If both are busy, browsing
  in either app still comes first.

### Things for Mugil to leave alone

- `~/.ninaivu` (Ninaivu-Mac's state folder: index, settings, thumbnails, keys).
- `~/Library/Caches/Ninaivu/`.
- The second-copy folder on the share, except to read it.
- Ninaivu-Mac's ports.

### Possible later links

- A "Open in Ninaivu-Mac" action in Mugil's Photos view, by link.
- A read-only Ninaivu-Mac endpoint that tells Mugil which files are photographs it
  already indexes, so Mugil can skip them. Not built yet.
