import datetime as dt
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from backend.db.models import Job, Base
from backend.scoring import matching as m


def test_rank_filters_and_protected_states(monkeypatch):
    p = {"skills": {"backend": ["Python", "FastAPI", "Java"]},
         "experience": [{"title": "Developer", "company": "Employer", "start": "2025-01", "end": "2025-12"}]}
    monkeypatch.setattr(m, "load_profile", lambda: p)
    monkeypatch.setattr(m.config, "load_keywords", lambda: {
        "locations": ["India", "Remote"], "target_roles": ["Python Developer"], "use_resume_roles": False})
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        def make(status="new", title="Python Developer", location="Pune"):
            return Job(source="lever", url="https://jobs.lever.co/team/id", company="Team",
                       description_raw="Build FastAPI apps with Python and JavaScript.",
                       location=location, title=title, status=status)
        jobs = [make(), make("skipped"), make("applied"), make("needs_review"),
                make(title="Senior Python Developer"), make(location="Remote, USA")]
        db.add_all(jobs)
        db.commit()
        assert m.rank_jobs(db, refresh=True)["queued"] == 1
        assert [j.status for j in jobs] == ["queued", "skipped", "applied", "needs_review", "scored", "scored"]
        assert m.Matcher(p).evaluate(jobs[0])["matched_skills"] == ["Python", "FastAPI"]
        assert m.rank_jobs(db)["scored"] == 0


def test_age_window():
    now = dt.datetime(2026, 1, 5)
    job = Job(posted_at=None)
    assert not m.within_window(job, 12, False, now)
    assert m.within_window(job, 12, True, now)
    job.posted_at = now - dt.timedelta(hours=12)
    assert m.within_window(job, 12, False, now)
    assert not m.within_window(job, 11, True, now)
    job.posted_at = now + dt.timedelta(hours=3)
    assert not m.within_window(job, 0, True, now)
