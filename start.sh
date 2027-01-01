#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [[ ! -x .venv/bin/python ]]; then
    printf '%s\n' 'Run bash setup.sh inside Debian first.'
    exit 1
fi
exec .venv/bin/python main.py "$@"
