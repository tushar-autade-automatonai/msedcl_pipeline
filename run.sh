#!/usr/bin/env bash
# Set up (first run) and start the dashboard on http://127.0.0.1:8000
set -euo pipefail
cd "$(dirname "$0")"
command -v exiftool >/dev/null || echo "WARNING: exiftool missing -> sudo apt install libimage-exiftool-perl"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi
[ -f .env ] || cp .env.example .env
exec .venv/bin/python -m app.cli serve "$@"
