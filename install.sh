#!/usr/bin/env bash
# Run as the desktop user. All program files stay in that account.
set -eu
cd "$(dirname "$0")"
for interpreter in python3 python3.14 python3.13 python3.12 python3.11; do
    if command -v "$interpreter" >/dev/null 2>&1 && "$interpreter" -c 'import sys;sys.exit(sys.version_info < (3,11))' 2>/dev/null; then
        exec "$interpreter" -B -m laserbox install "$@"
    fi
done
echo "Install Python 3.11 or later from https://www.python.org/downloads/ and try again." >&2
exit 1
