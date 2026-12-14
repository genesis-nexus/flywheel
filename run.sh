#!/bin/sh
# Start the local and central Flywheel consoles.
set -eu
root=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
if ! command -v python3 >/dev/null 2>&1; then
    echo "Install Python 3.12 or newer, then run this command again." >&2
    exit 1
fi
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' >/dev/null 2>&1; then
    echo "Flywheel needs Python 3.12 or newer. On macOS, run: brew install python" >&2
    exit 1
fi
exec python3 "$root/scripts/dev.py" "$@"
