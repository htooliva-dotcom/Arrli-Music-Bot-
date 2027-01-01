#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
umask 077
if [[ -n ${TERMUX_VERSION:-} && ! -f /etc/debian_version ]]; then
    printf '%s\n' 'Run this script inside Debian. See README.md.'
    exit 1
fi
if ! command -v ffmpeg >/dev/null || ! dpkg -s python3-venv ca-certificates >/dev/null 2>&1; then
    apt-get update
    apt-get install -y python3-venv ffmpeg ca-certificates
fi
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py setup
