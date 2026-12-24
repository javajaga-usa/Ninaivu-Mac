# Checking the portable downloads

Every build the release workflow makes (`.github/workflows/release.yml`) is
used as a household would use it before it can be released, on a Mac with
Apple silicon. The same job runs on every pull request that touches the
build, Extras or the desktop launchers.

## Running it

    python tools/check_portable.py check <download>

Unpacks the download and checks, with the download's own Python only:

- its Python is the one `installers/python-version.txt` names (the same
  CPython on every system), and packages install into the folder;
- what the system would otherwise need is inside: ffmpeg and ffprobe (with
  every ffmpeg on the PATH hidden), libheif, Tk, OpenCV, RAW, Tamil text
  layout, TLS and pip;
- the Control Panel opens and draws;
- the first start on a library with Tamil and accented names, a folder with
  a space, an iPhone HEIC and a video: the first administrator is made, and
  every file is indexed with its EXIF date, a thumbnail, and the video's
  length;
- one Get on the AI models page brings the English voice with the software it
  runs on, which reads a letter aloud, and changes nothing inside the app;
- a second start on the same folder, and no photograph changed.

`--no-ai` leaves the AI step out (it needs PyPI and Hugging Face).

GitHub's Macs cannot build the helper that speaks to Core ML, so there the
search model is not run, and the check says so. Before a release, run it on a
Mac that can. It keeps to a folder of its own, away from a Ninaivu that is
already on that Mac, its desktop widgets and its Spotlight. It opens the
Control Panel for a moment, unless `--no-window` leaves that to GitHub's Mac.
