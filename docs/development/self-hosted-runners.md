# Running the checks on the Mac Studio

This edition is for one machine, so its checks run on that machine: two
self-hosted GitHub Actions runners on the household's Mac Studio. The full
test tier takes minutes there where it takes the better part of an hour on
GitHub's hosted macOS runners, the two runners share one run's jobs between
them, and nothing about the checks depends on a machine GitHub lends for the
occasion. GitHub's own runners remain the fallback: unset the repository
variable `MAC_RUNNER` and every job goes back to `macos-15` and `ubuntu-latest`
as before, so the setup below can be undone at any time.

## What is installed

| Piece | Where |
| --- | --- |
| Two runner instances, actions/runner 2.339.1 (osx-arm64) | `~/actions-runner-spectrum` and `~/actions-runner-spectrum-2` |
| Their LaunchAgents (start at login, restart if they exit) | `~/Library/LaunchAgents/com.ninaivu.spectrum.runner{1,2}.plist` |
| Their logs | `~/Library/Logs/ninaivu-spectrum-runner{1,2}.log` |
| The label both carry | `ninaivu-spectrum-mac` |
| The repository variable that asks for them | `MAC_RUNNER` = `ninaivu-spectrum-mac` |

Every macOS job in `tests.yml`, `release.yml` and `ai-engine.yml` runs on
`${{ vars.MAC_RUNNER || 'macos-15' }}`: the label at home when the variable
is set, GitHub's hosted Apple-silicon runners when it is not. The docs site
(`docs.yml`) still builds on `ubuntu-latest` — a public repository's Linux
minutes are free, and the site needs no Apple hardware.

Two runner instances rather than one because a single run has six jobs
(Lint, the full tier, the upgrade check, the browser tests on two engines,
the dependency audit), and one runner would take them one after the other.
They share this machine's caches — pip's download cache under
`~/Library/Caches/pip`, Playwright's browser builds under
`~/Library/Caches/ms-playwright` — so the second instance is usually as fast
as the first.

## Why the jobs do not use actions/setup-python here

`actions/setup-python` hardcodes `AGENT_TOOLSDIRECTORY` to
`/Users/runner/hostedtoolcache` on macOS, and its macOS installer then runs
`sudo installer -pkg` into that directory. On GitHub's own runners that works:
the `runner` account there has passwordless sudo. On a runner at home it does
not — `/Users/runner` cannot be created without root — so every job that asked
for setup-python failed at that one step.

The jobs instead use this repository's own composite action,
[`.github/actions/machine-python`](../../.github/actions/machine-python/action.yml):

- It looks for the machine's interpreter of the version the project asks
  for — the action's `python-version` input, `3.14` by default: the version
  every `pyproject.toml` here requires, the version the constraints are
  resolved against, and the newest one a dependency of the project
  (onnxruntime, for the segmentation and OCR sets) publishes a build for.
  An interpreter newer than that is not a substitute for it: the pinned
  dependency set does not install on one yet.
- It puts that interpreter in a virtual environment of the job's own (Homebrew's
  Python is externally managed, but a venv is exempt from that marker) and puts
  it first on the PATH, so the job's bare `python`, `pip` and test tools all
  resolve to it.
- It sets a `machine` output: true when the machine's own Python is now first
  on the PATH, false when the machine has none of the requested version.

Each job that needs Python then has, beside the action, the fallback as its own
step: `actions/setup-python`, pinned as every action here is, running only when
the action's `machine` output is false — which is the case on GitHub's hosted
runners, where the download does work. The fallback is a step of the workflow
rather than of the action because the runner resolves a reference kept inside a
local action through a different path than the workflow's own, and that path
could not find the pinned setup-python on the runner at home (19 Dec 2026);
the workflow's own reference to the same pin has resolved every run.

The machine's default `python3` is Homebrew's 3.15; the checks use the
machine's `python3.14` (3.14.10) instead, because that is the version the
project asks for and the version its pinned dependencies install on. When the
project asks for a newer version — its `pyproject.toml`s and these workflows
moving together — the action follows.

## Managing them

Both runners are LaunchAgents of the logged-in user; they start at login and
are restarted if they exit.

```sh
# Are they awake?
launchctl print gui/$(id -u)/com.ninaivu.spectrum.runner1 | grep state
gh api repos/javajaga-usa/Ninaivu-Spectrum/actions/runners \
  --jq '.runners[] | .name + " " + .status'

# Stop one (a job waits while it is stopped; the other still runs)
launchctl bootout gui/$(id -u)/com.ninaivu.spectrum.runner1
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.ninaivu.spectrum.runner1.plist

# Take the whole setup off the machine: stop both, delete the plists and the
# two directories, then remove the runners from the repository (the Actions
# page, or DELETE /repos/javajaga-usa/Ninaivu-Spectrum/actions/runners/<id>),
# and unset the MAC_RUNNER variable.
```

To put them back: download the osx-arm64 tar.gz of the runner release from
the repository's Actions → Runners page, unpack each into its directory,
`./config.sh --url https://github.com/javajaga-usa/Ninaivu-Spectrum
--token <registration token> --labels ninaivu-spectrum-mac --unattended`,
and write the two plists above (the runner release no longer ships a macOS
service installer; the LaunchAgents are the service).

## Things to know

- The Mac is also the machine the app runs on. A full run keeps several cores
  busy for a while; the nightly run and any push to `main` bring it on its own.
- The release gate waits for a fully green Tests & Linting run on the commit
  being tagged (a push to `main`, or "Run workflow"), so a release waits for
  the Mac too — as it waits for any machine.
- The macOS download of a release is signed and notarised only when the Apple
  signing secrets are set ([signing-releases.md](signing-releases.md));
  without them it goes out unsigned, and the release notes say so.
- A run never writes to the repository: the runners work under their own
  `_work` folders, and the workflows ask for read-only permissions except the
  one job that publishes a release.