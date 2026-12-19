#!/usr/bin/env bash
#
# One discovery and local ranking pass, or a separate foreground loop with
# --loop. For dashboard stop controls use python jobctl.py start instead.
#
set -euo pipefail
cd "$(dirname "$0")"

if [ -d ".venv" ]; then
  # shellcheck disable=SC1091
  if [ -f ".venv/Scripts/activate" ]; then
    source .venv/Scripts/activate   # Windows (Git Bash / MINGW)
  elif [ -f ".venv/bin/activate" ]; then
    source .venv/bin/activate       # Linux / macOS
  fi
fi

PY="${PYTHON:-python3}"

if [ ! -f ".env" ]; then
  echo "No .env found — creating one from .env.example. Edit it before real use."
  cp .env.example .env
fi

if [ "${1:-}" = "--loop" ]; then
  echo "Starting pipeline loop (interval from settings; Ctrl-C to stop)…"
  exec "$PY" -m scheduler.runner
else
  echo "Discovering and ranking public job listings…"
  exec "$PY" -m scheduler.runner --once
fi
