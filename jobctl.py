"""Launch the local dashboard and API together or control an existing worker."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

import requests

ROOT = Path(__file__).resolve().parent
API = "http://127.0.0.1:8000"


def launch():
    os.chdir(ROOT)
    env = dict(os.environ, BACKEND_URL=API)
    commands = [
        ["uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
        ["streamlit", "run", "dashboard/app.py", "--server.address", "127.0.0.1",
         "--server.port", "8501", "--browser.gatherUsageStats", "false"],
    ]
    children = []
    try:
        for args in commands:
            proc = subprocess.Popen([sys.executable, "-m", *args], env=env)
            children.append(proc)
            if args[0] == "uvicorn":
                for _ in range(80):
                    if proc.poll() is not None:
                        raise SystemExit("API could not start. Check port 8000.")
                    try:
                        if requests.get(API + "/health", timeout=0.4).ok:
                            break
                    except requests.RequestException:
                        pass
                    time.sleep(0.25)
                else:
                    raise SystemExit("API startup timed out.")
        print("Dashboard at http://127.0.0.1:8501 · Ctrl+C to quit", flush=True)
        while all(child.poll() is None for child in children):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        if len(children) == 2 and children[0].poll() is None:
            try:
                requests.post(API + "/worker/stop", timeout=2)
            except requests.RequestException:
                pass
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()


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
            sys.exit("Could not reach the local API. Start python jobctl.py first.")
