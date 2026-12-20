"""Launch the local dashboard and API together or control an existing worker."""
import argparse
import os
from pathlib import Path
import socket
from contextlib import ExitStack
import sys

import requests

ROOT = Path(__file__).resolve().parent
API_PORT = int(os.getenv("BACKEND_PORT", "8000"))
UI_PORT = int(os.getenv("DASHBOARD_PORT", "8501"))
API = f"http://127.0.0.1:{API_PORT}"


def launch():
    """One event loop and one coordinator, also reachable on the original API port."""
    import uvicorn

    os.chdir(ROOT)
    with ExitStack() as stack:
        sockets = []
        for port in dict.fromkeys((UI_PORT, API_PORT)):
            listener = stack.enter_context(socket.socket())
            try:
                listener.bind(("127.0.0.1", port))
            except OSError as exc:
                raise SystemExit(f"Could not start jobctl on port {port}: {exc}") from exc
            sockets.append(listener)
        print(f"Dashboard at http://127.0.0.1:{UI_PORT} - Ctrl+C to quit", flush=True)
        from backend.main import app
        app.state.restore_jobctl_session = True
        config = uvicorn.Config(app, proxy_headers=False, access_log=False)
        try:
            uvicorn.Server(config).run(sockets=sockets)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["serve", "status", "stop", "start", "preview"], default="serve", nargs="?")
    args = parser.parse_args()
    if args.command == "serve":
        launch()
    else:
        try:
            if args.command == "status":
                response = requests.get(API + "/worker", timeout=5)
            elif args.command == "stop":
                response = requests.post(API + "/worker/stop", timeout=5)
            else:
                response = requests.post(API + "/worker/start", timeout=5, json={
                    "mode": "preview" if args.command == "preview" else "discover",
                })
            print(response.text)
            sys.exit(0 if response.ok else 1)
        except requests.RequestException:
            if args.command == "stop":
                os.chdir(ROOT)
                from backend.db.session import SessionLocal, init_db
                from scheduler.runner import save_session
                init_db()
                with SessionLocal() as db:
                    save_session(db)
                sys.exit("API unreachable. Cleared restart approval. Check any running worker directly.")
            sys.exit("Could not reach the local API. Start python jobctl.py first.")
