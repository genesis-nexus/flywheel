#!/bin/sh
# Start the local and central Flywheel consoles.
# Kept for muscle memory: it hands over to the flywheel command, which finds a suitable Python
# the same way, so there is one interpreter rule in the package instead of two.
set -eu
case "$0" in
    */*) root=$(CDPATH= cd -P "${0%/*}" && pwd) ;;
    *) root=$(CDPATH= cd -P . && pwd) ;;
esac
exec "$root/flywheel" start "$@"
