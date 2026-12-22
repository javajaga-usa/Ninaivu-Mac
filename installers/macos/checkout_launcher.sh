#!/bin/sh
# Ninaivu.app/Contents/MacOS/ninaivu-launcher in the app made for a checkout
# (build.sh --checkout, which writes the first line's `root=` above this).
# Runs the checkout's own Python; nothing is kept in the app.
here=$(cd "$(dirname "$0")/.." && pwd -P)          # Ninaivu.app/Contents
unset PYTHONHOME PYTHONPATH NINAIVU_HOME
export NINAIVU_LAUNCHER="$here/MacOS/ninaivu"      # what the Desktop shortcuts open
python="$root/.venv/bin/python"
if [ ! -x "$python" ] || ! cd "$root"; then
    echo "Ninaivu's folder is not where this app was made for: $root. Double-click launcher/Ninaivu.command in the folder it is in now; it makes this app again." >&2
    exit 1
fi
case "${1:-}" in
    --where)
        printf 'NINAIVU_CHECKOUT=%s\nNINAIVU_PYTHON=%s\n' "$root" "$python"
        exit 0 ;;
    --bridge) shift; exec "$python" -m ninaivu.desktop.bridge "$@" ;;
esac
exec "$python" -m ninaivu.desktop.app "$@"
