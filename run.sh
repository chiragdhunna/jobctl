#!/usr/bin/env bash
# Serve the dashboard and API in one local process.
set -euo pipefail
cd "$(dirname "$0")"

# --- venv (optional) ------------------------------------------------------- #
if [ -d ".venv" ]; then
  # shellcheck disable=SC1091
  if [ -f ".venv/Scripts/activate" ]; then
    source .venv/Scripts/activate   # Windows (Git Bash / MINGW)
  elif [ -f ".venv/bin/activate" ]; then
    source .venv/bin/activate       # Linux / macOS
  fi
fi

PY="${PYTHON:-python3}"

# --- first-run helpers ----------------------------------------------------- #
if [ ! -f ".env" ]; then
  echo "No .env found — creating one from .env.example. Edit it before real use."
  cp .env.example .env
fi

exec "$PY" jobctl.py
