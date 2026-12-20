"""Offline worker acceptance tests. All posting and delivery edges are isolated."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace
import threading
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from automation import ats_apply as forms
from backend.db.models import Base, AgentRun, Application, Job, utcnow
from backend.db.session import get_db
from backend.main import app
from backend.resume_tailor import studio
from scheduler import runner

PROFILE = {"name": "Pat Doe", "first_name": "Pat", "last_name": "Doe", "verified": True,
           "email": "pat@example.org", "skills": {"languages": ["Python", "FastAPI", "Java"]}}


def posting(**kwargs):
    return Job(**dict({"title": "Python Developer", "company": "Team", "source": "lever",
                       "url": "https://jobs.lever.co/team/id", "location": "Pune, India",
                       "description_raw": "Python and FastAPI for Java migration",
                       "posted_at": utcnow()}, **kwargs))


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'isolated.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(runner, "DB_PATH", str(tmp_path / "isolated.db"))
    monkeypatch.setattr(runner.config, "AUTOMATION_DRY_RUN", True)
    monkeypatch.setattr(studio, "RESUME_DIR", tmp_path)
    monkeypatch.setattr(runner, "load_profile", lambda: PROFILE.copy())
    monkeypatch.setattr("backend.scoring.matching.load_profile", lambda: PROFILE.copy())
    monkeypatch.setattr(runner, "run_ats_scrape", lambda *args, **kwargs: {})
    monkeypatch.setattr(runner, "run_web_scrape", lambda *args, **kwargs: {})
    with Session(engine, expire_on_commit=False) as db:
        yield db
    engine.dispose()


def test_no_live_implicit_or_unverified(monkeypatch, db):
    with pytest.raises(ValueError, match="explicit"):
        runner.validate_start(runner.Options(mode="live", confirm=True))
    monkeypatch.setattr(runner.config, "AUTOMATION_DRY_RUN", False)
    with pytest.raises(ValueError, match="explicit"):
        runner.validate_start(runner.Options(mode="live"))
    monkeypatch.setattr(runner, "load_profile", lambda: {"verified":False})
    with pytest.raises(ValueError, match="Confirm"):
        runner.validate_start(runner.Options(mode="live", confirm=True))


def test_preview_does_not_upload_or_consume_queue(db, monkeypatch):
    db.add_all([posting(), posting(posted_at=None), posting(posted_at=utcnow()-dt.timedelta(days=20))])
    db.commit()
    monkeypatch.setattr(forms, "open_context", lambda pw: pytest.fail("preview opened browser"))
    opts = runner.Options(mode="preview")
    first = runner.run_pipeline_cycle(db, options=opts)
    assert first["applications"]["prepared"] == 1
    assert runner.run_pipeline_cycle(db, options=opts)["applications"]["prepared"] == 0
    assert db.query(Application).count() == 0
    assert db.query(Job).filter_by(status="queued").count() == 3
    assert db.query(AgentRun).filter_by(status="success").count() == 2


@pytest.mark.parametrize("provider,expected", [("ollama", [True, False]), ("gemini", [False, False])])
def test_local_letter_ranking_cannot_call_cloud_or_stall_a_whole_batch(db, monkeypatch, provider, expected):
    db.add_all([posting(), posting(url="https://jobs.lever.co/team/id-2")])
    db.commit()
    monkeypatch.setattr(runner, "load_profile", lambda: {**PROFILE, "master_cv": "a"*64})
    monkeypatch.setattr(runner.config, "LOCAL_LETTER_RANKING", True)
    monkeypatch.setattr(runner.config, "LLM_PROVIDER", provider)
    build = Mock(return_value={"ranked_by_model": False, "method": "local", "resume_version_id": 42})
    monkeypatch.setattr(runner, "packet_for_job", build)
    result = runner.run_pipeline_cycle(db, options=runner.Options(mode="preview"))
    assert result["applications"]["prepared"] == 2
    assert [call.kwargs["use_ai"] for call in build.call_args_list] == expected


@pytest.mark.parametrize("uncertain", [False, True])
def test_ambiguous_result_never_replayed(db, monkeypatch, uncertain):
    db.add(posting())
    db.commit()
    def refresh_board(db, *args, **kwargs):
        db.query(Job).update({Job.last_seen_at: utcnow()})
        db.commit()
        return {}
    monkeypatch.setattr(runner, "run_ats_scrape", refresh_board)
    opts = runner.Options(mode="live", confirm=True)
    monkeypatch.setattr(runner.config, "AUTOMATION_DRY_RUN", False)
    from unittest.mock import MagicMock
    monkeypatch.setattr("playwright.sync_api.sync_playwright", MagicMock())
    monkeypatch.setattr(forms, "open_context", lambda pw: Mock())
    fake = Mock(side_effect=TimeoutError if uncertain else None, return_value="received")
    monkeypatch.setattr(forms, "submit", fake)
    runner.run_pipeline_cycle(db, options=opts)
    job = db.scalars(select(Job)).one()
    assert job.status == ("needs_review" if uncertain else "applied")
    attempt = db.query(Application).one()
    assert attempt.status == ("pending_review" if uncertain else "submitted")
    job.status = "queued"
    db.commit()
    runner.run_pipeline_cycle(db, options=opts)
    fake.assert_called_once()


def test_single_worker_stops_even_during_cycle(monkeypatch):
    started = threading.Event()
    def cycle(*, stopped, **kwargs):
        started.set()
        assert unit.cancel.wait(2) and stopped()
        return {}
    monkeypatch.setattr(runner, "run_pipeline_cycle", cycle)
    monkeypatch.setattr(runner, "_interval", lambda: 60)
    unit = runner.Worker()
    unit.start(runner.Options())
    assert started.wait(2)
    with pytest.raises(ValueError):
        unit.start(runner.Options())
    unit.stop()
    unit.thread.join(2)
    assert not unit.status()["running"] and unit.status()["stage"] == "stopped"


def test_opt_in_resumes_only_for_same_verified_applicant_and_stop_revokes(db, monkeypatch):
    unit = Mock()
    assert not runner.restore_session(db, unit)
    monkeypatch.setattr(runner.config, "AUTOMATION_DRY_RUN", False)
    options = runner.Options(mode="live", confirm=True, continuous=True, remember=True)
    runner.save_session(db, options)
    assert runner.restore_session(db, unit)
    unit.start.assert_called_once_with(options)
    runner.save_session(db)
    assert not runner.restore_session(db, unit)
    runner.save_session(db, options)
    monkeypatch.setattr(runner, "load_profile", lambda: dict(PROFILE, email="someoneelse@example.org"))
    assert not runner.restore_session(db, unit)
    unit.start.assert_called_once()


def test_cannot_remember_unapproved_or_one_off_runs(db, monkeypatch):
    monkeypatch.setattr(runner.config, "AUTOMATION_DRY_RUN", False)
    with pytest.raises(ValueError):
        runner.save_session(db, runner.Options(mode="live", remember=True))
    with pytest.raises(ValueError):
        runner.save_session(db, runner.Options(mode="live", remember=True, confirm=True, continuous=False))
    assert not runner.restore_session(db, Mock())


def test_continuous_worker_recovers_from_lock_contention(monkeypatch):
    unit = runner.Worker()
    f = Mock(side_effect=[runner.Timeout("busy"), {}])
    monkeypatch.setattr(runner, "run_pipeline_cycle", f)
    monkeypatch.setattr(runner, "_interval", lambda: 60)
    monkeypatch.setattr(unit.cancel, "wait", lambda seconds: unit.cancel.set() if seconds > 300 else None)
    unit._loop(runner.Options())
    assert f.call_count == 2 and unit.status()["stage"] == "stopped"


def test_api_filter_and_import(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            body = dict(title="Python Developer", company="Company", url="https://linkedin.com/jobs/view/123",
                        location="India", description="Python FastAPI and Java")
            assert client.post("/worker/import", json=body).json()["created"]
            assert client.post("/worker/import", json=body).json()["created"] is False
            assert client.get("/jobs/recommended?include_undated=false").json() == []
            assert client.get("/jobs/recommended").json()[0]["source"] == "linkedin"
            assert client.get("/worker").json()["counts"] == {"queued": 1}
            assert client.post("/worker/start", json={"mode":"live","confirm":True}).status_code == 403
            assert client.post("/worker/start", headers={"Origin":"https://other.invalid"}, json={}).status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_host_matching():
    assert not forms.portal_url(posting(url="https://jobs.lever.co.other.com/test"))
    assert not forms.portal_url(posting(url="https://jobs.lever.co@other.com/test"))
    assert not forms.portal_url(posting(url="http://jobs.lever.co/test"))
    assert forms.portal_url(posting(url="https://jobs.lever.co/a/b?source=x")) == "https://jobs.lever.co/a/b/apply?source=x"


@pytest.mark.parametrize("source, required, cancel", [
    ("lever", False, False), ("lever", True, False), ("lever", False, True),
    ("ashby", False, False), ("greenhouse", False, False), ("workday", False, False)
])
def test_offline_form_submission(tmp_path, monkeypatch, source, required, cancel):
    from playwright.sync_api import sync_playwright, Error
    monkeypatch.setattr(runner.config, "AUTOMATION_DRY_RUN", False)
    path = tmp_path / "test.pdf"
    path.write_bytes(b"%PDF-1.4")
    content = """
    <form method="post" onsubmit="event.preventDefault(); document.body.innerHTML='<div>Thank you for applying</div>'">
    <input name="email" type=email required><input name="resume" type=file>
    """ + ('<input aria-label="Visa required?" required>' if required else "") + """
    <button>Submit Application</button></form>"""
    urls = {"greenhouse": "https://job-boards.greenhouse.io/team/jobs/1",
            "lever": "https://jobs.lever.co/team/1",
            "ashby": "https://jobs.ashbyhq.com/team/1",
            "workday": "https://example.wd1.myworkdayjobs.com/en-US/site/job/test/1"}
    if source == "workday":
        monkeypatch.setattr(runner.config, "ats_companies", lambda: {
            "workday": [{"site_url": "https://example.wd1.myworkdayjobs.com/en-US/site"}]
        })
        content = ('<span>pat@example.org</span><button data-automation-id="applyButton">Apply</button>'
                   '<button>Apply Manually</button><main>' + content + '</main>')
    if source == "ashby":
        content = '<button>Application</button>' + content
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Install Chromium to test forms")
            raise
        page = browser.new_page(offline=True, service_workers="block")
        page.route("**/*", lambda route: route.fulfill(status=200, body=content, content_type="text/html"))
        def stop():
            return cancel and bool(page.locator('input[type=file]').count()) and bool(page.locator('input[type=file]').input_value())
        try:
            args = (page, posting(source=source, url=urls[source]), dict(pdf_path=str(path)), PROFILE, stop)
            if required or cancel:
                with pytest.raises(forms.Review, match="Visa|Stopped"):
                    forms.submit(*args)
                assert page.locator("form").count()
            else:
                assert "Confirmed" in forms.submit(*args)
        finally:
            browser.close()


@pytest.mark.parametrize("phrase", [
    "6+ years of software development experience",
    "3–5 years of hands-on software engineering experience",
    "Minimum 4 years' experience",
    "10+ years shipping products",
    "8-12 yrs",
])
def test_experience_screening(phrase):
    from backend.scoring.matching import Matcher
    job = posting(title="Python Engineer " + phrase)
    result = Matcher(PROFILE).evaluate(job)
    assert not result["eligible"]
    assert "years" in " ".join(result["gaps"])


def test_greenhouse_can_replace_file_input_during_upload(monkeypatch, tmp_path):
    from playwright.sync_api import sync_playwright, Error
    monkeypatch.setattr(runner.config, "AUTOMATION_DRY_RUN", False)
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4")
    html = """
      <form id="application-form" onsubmit="event.preventDefault();document.body.innerHTML='Application submitted'">
        <input type=text aria-label="Email" required>
        <input type=file id=resume onchange="this.remove()">
        <button>Submit application</button>
      </form>"""
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Install Chromium to test forms")
            raise
        try:
            page = browser.new_page(offline=True, service_workers="block")
            page.route("**/*", lambda route: route.fulfill(status=200, body=html, content_type="text/html"))
            j = posting(source="greenhouse", url="https://job-boards.greenhouse.io/team/jobs/1")
            assert "Confirmed" in forms.submit(page, j, {"pdf_path": str(cv)}, PROFILE, lambda: False)
        finally:
            browser.close()


def test_review_required_before_retry(db, monkeypatch):
    job = posting(status="queued")
    db.add(job)
    db.commit()
    attempt = runner._claim(db, job)
    assert runner._claim(db, job) is None
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            url = f"/applications/{attempt.id}/resolve"
            assert client.post(url, json={"decision": "retry"}).status_code == 422
            approval = {"decision": "retry", "verified_on_portal": True}
            monkeypatch.setattr(runner.worker, "status", lambda: dict(running=True, stage="applications"))
            assert client.post(url, json=approval).status_code == 409
            monkeypatch.setattr(runner.worker, "status", lambda: dict(running=True, stage="waiting"))
            assert client.post(url, json=approval).json()["status"] == "not_submitted"
            assert client.post(url, json=approval).status_code == 409
            runner.rank_jobs(db)
            assert runner._claim(db, job)
            assert db.query(Application).count() == 2
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("outcome", ["verified", "expired", "closed", "stopped", "redirected"])
def test_handoff_requires_a_visible_same_origin_receipt(db, outcome):
    job = posting(status="queued")
    db.add(job)
    db.commit()
    attempt = runner._claim(db, job)
    page = Mock()
    page.url = "https://jobs.lever.co/team/id" if outcome != "redirected" else "https://other.invalid/"
    page.is_closed.side_effect = [outcome == "closed", False, True]
    page.get_by_text.return_value.first.is_visible.return_value = True
    pending = [(page, attempt, job, 0 if outcome == "expired" else float("inf"))]
    counts = {"review": 1, "submitted": 0}
    runner._wait_for_verification(db, pending, counts, lambda: outcome == "stopped", Mock())
    assert (attempt.status == "submitted") == (outcome == "verified")
    assert (job.status == "applied") == (outcome == "verified")
    assert counts["submitted"] == int(outcome == "verified")
    page.click.assert_not_called()
