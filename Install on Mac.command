#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
bash ./install.sh "$@"
result=$?
if [ -t 0 ]; then
    read -r -p "Press Return to close this window." _
fi
exit "$result"
