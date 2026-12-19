"""Database engine / session setup.

Reads DB_PATH from the environment (via .env). Phase 2 introduces a richer
`backend.config` module; this module intentionally stays dependency-light so it
can be imported very early (e.g. by init_db.py) without pulling in YAML config.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.db.models import Base

load_dotenv()

DB_PATH = os.getenv("DB_PATH", "./data/jobs.db")


def _ensure_parent_dir(path: str) -> None:
    parent = Path(path).expanduser().resolve().parent
    parent.mkdir(parents=True, exist_ok=True)


_ensure_parent_dir(DB_PATH)

# check_same_thread=False lets the SQLite connection be shared across FastAPI's
# threadpool and the APScheduler worker thread.
engine = create_engine(
    f"sqlite:///{Path(DB_PATH).expanduser().resolve()}",
    connect_args={"check_same_thread": False, "timeout": 15},
    echo=False,
    future=True,
)

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
    class_=Session,
)


def init_db() -> None:
    """Create all tables if they do not already exist."""
    _ensure_parent_dir(DB_PATH)
    Base.metadata.create_all(bind=engine)
    # Upgrade existing local installs in place. Never infer posting date from
    # discovery date. A writer lock serializes simultaneous API/CLI startups.
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(jobs)")}
        if "last_seen_at" not in columns:
            conn.exec_driver_sql("ALTER TABLE jobs ADD COLUMN last_seen_at DATETIME")
        if "posted_at" not in columns:
            conn.exec_driver_sql("ALTER TABLE jobs ADD COLUMN posted_at DATETIME")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_jobs_url ON jobs(url)")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_jobs_fit ON jobs(status,fit_score,posted_at)")
        conn.commit()


def get_db() -> Iterator[Session]:
    """FastAPI dependency that yields a session and always closes it."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
