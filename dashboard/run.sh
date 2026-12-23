#!/usr/bin/env bash
# Start the stage-approval dashboard on http://127.0.0.1:8100
set -e
cd "$(dirname "$0")/.."
if [ ! -f dashboard/web/dist/index.html ]; then
  (cd dashboard/web && npm install && npm run build)
fi
exec .venv/bin/python -m dashboard.server
