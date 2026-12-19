import datetime as dt
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.db import session
from backend.db.models import Base, Job
from backend.scrapers.base import ScrapedJob, collect_sources, posting_time, title_matches_roles


def test_time_and_roles():
    now = dt.datetime(2026, 3, 6)
    assert posting_time("2026-03-06T05:30:00+05:30") == now
    assert posting_time("Posted 2 days ago", now) == dt.datetime(2026, 3, 4)
    assert posting_time("Posted 30+ Days Ago") is None
    assert posting_time("bad value") is None
    assert posting_time(1700000000000) == posting_time(1700000000)
    assert not title_matches_roles("JavaScript Engineer", ["Java Developer"])


def test_migration_backfill_and_failure_isolation(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Job(source="test", external_id="a", url="https://a", title="t", company="c", status="applied"))
        db.commit()
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE jobs DROP COLUMN posted_at")
    monkeypatch.setattr(session, "engine", engine)
    session.init_db()
    session.init_db()

    class Board:
        source = "test"

        def scrape(self):
            return [ScrapedJob("test", "a", "t", "c", "https://a", posted_at="2026-01-10")]

    class Broken:
        source = "bad"

        def scrape(self):
            raise ValueError("private")

    with Session(engine) as db:
        result = collect_sources(db, [Board(), Broken()], {})
        assert result == {"test": {"new": 0, "found": 1}, "bad": {"error": "ValueError"}}
        job = db.scalars(select(Job)).one()
        assert job.status == "applied" and job.posted_at == dt.datetime(2026, 1, 10)
    engine.dispose()
