#!/usr/bin/env bash
#
# run.sh — start the INTERACTIVE app:
#   1. FastAPI backend    (http://127.0.0.1:8000)
#   2. Streamlit dashboard (http://127.0.0.1:8501)
#
# Choose a worker mode in the dashboard. The default is idle.
# Ctrl-C stops both processes.
#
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

echo "Initializing database…"
"$PY" init_db.py

BACKEND_PORT="${BACKEND_PORT:-8000}"
DASHBOARD_PORT="${DASHBOARD_PORT:-8501}"
export BACKEND_URL="${BACKEND_URL:-http://127.0.0.1:${BACKEND_PORT}}"

pids=()
cleanup() {
  echo ""
  echo "Shutting down…"
  for pid in "${pids[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "Starting FastAPI backend on :${BACKEND_PORT}…"
"$PY" -m uvicorn backend.main:app --host 127.0.0.1 --port "${BACKEND_PORT}" &
pids+=($!)

sleep 3

echo "Starting Streamlit dashboard on :${DASHBOARD_PORT}…"
"$PY" -m streamlit run dashboard/app.py \
  --server.port "${DASHBOARD_PORT}" --server.address 127.0.0.1 &
pids+=($!)

echo ""
echo "──────────────────────────────────────────────────────────"
echo "  Backend   : http://127.0.0.1:${BACKEND_PORT}  (docs at /docs)"
echo "  Dashboard : http://127.0.0.1:${DASHBOARD_PORT}"
echo ""
echo "  Choose Start worker in the dashboard for discovery."
echo "  Ctrl-C to stop."
echo "──────────────────────────────────────────────────────────"

wait
