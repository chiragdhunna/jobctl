"""Never initialize the operator's database during the test suite."""
import os
from tempfile import TemporaryDirectory
from pathlib import Path

sandbox = TemporaryDirectory(prefix="jobctl-tests-")
os.environ["DB_PATH"] = str(Path(sandbox.name) / "jobs.db")

def pytest_sessionfinish(session, exitstatus):
    from backend.db.session import engine
    engine.dispose()
