"""Use the real HTTP and browser interfaces with an isolated DB and synthetic profile."""
import datetime as dt
import json
import socket
import threading
import time
from unittest.mock import Mock

import pytest
import uvicorn
from fastapi.testclient import TestClient
from playwright.sync_api import Error, expect, sync_playwright
from pypdf import PdfReader
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend import config, profile
from backend.db.models import Base, Job, utcnow
from backend.db.session import get_db, init_db
from backend.main import app
from backend.outreach import gmail
from backend.resume_tailor import studio
from scheduler import runner


def test_dashboard_origin_boundaries_and_bookmarks(monkeypatch):
    init_db()  # TestClient without lifespan still needs the isolated settings table.
    monkeypatch.setattr(gmail, "status", lambda: {"connected": False})
    client = TestClient(app, base_url="http://127.0.0.1:8501", client=("127.0.0.1", 5000))
    assert client.get("/CV_Studio", follow_redirects=False).headers["location"] == "/#cv"
    assert "frame-ancestors 'none'" in client.get("/").headers["content-security-policy"]
    other = {"Origin": "https://other.invalid"}
    local = {"Origin": str(client.base_url).rstrip("/")}
    assert client.get("/outreach/gmail/status", headers=local).status_code == 200
    assert client.get("/outreach/gmail/status", headers=other).status_code == 403
    assert client.post("/worker/start", json={"mode": "live"}, headers=other).status_code == 403
    monkeypatch.setattr(config, "ats_companies", lambda: {"lever": ["example"]})
    monkeypatch.setattr(runner.worker, "start", lambda opts: {"mode": opts.mode})
    assert client.post("/worker/start", json={"mode": "live"}, headers=local).json()["mode"] == "live"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        try:
            chromium = pw.chromium.launch()
        except Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Install Chromium with python -m playwright install chromium")
            raise
        yield chromium
        chromium.close()


@pytest.fixture
def page(browser, tmp_path, monkeypatch):
    monkeypatch.setattr(profile, "PROFILE_PATH", tmp_path / "user.json")
    monkeypatch.setattr(studio, "RESUME_DIR", tmp_path / "files")
    monkeypatch.setattr(config, "AUTOMATION_DRY_RUN", False)
    monkeypatch.setattr(config, "ats_companies", lambda: {"greenhouse": ["sample"]})
    monkeypatch.setattr(gmail, "status", lambda: {"connected": True, "sender": "me@example.org", "allow_send": True})
    monkeypatch.setattr(gmail, "access_token", Mock(side_effect=AssertionError("No Gmail access")))
    monkeypatch.setattr(runner.worker, "start", Mock(side_effect=AssertionError("No real worker")))
    profile.save_profile(profile.Profile(
        name="Alex Example", email="me@example.org", verified=True,
        skills={"Languages": ["Python", "C++", "FastAPI"]}, summary="Developer & maintainer",
        experience=[{"title": "Engineer", "company": "ABC", "highlights": ["Built Python tools."]}],
        projects=[{"name": "App", "tech": ["Python"], "description": "Python project"}],
        links={"github": "https://github.com/sample"}, education=[{"institution": "ABC", "degree": "BSc"}],
        answers={"Can you travel?": "Occasionally"}, certifications=["Dev"],
        preferences={"remote_ok": False, "expected_salary_lpa": 4.5}
    ))
    engine = create_engine(f"sqlite:///{tmp_path / 'ui.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for i in range(23):
            db.add(Job(source="greenhouse", title="Python Developer", company=f"Team {i}",
                       location="Bengaluru", url=f"https://example.org/{i}", fit_score=95-i,
                       status="queued" if i==0 else "scored", posted_at=utcnow()-dt.timedelta(days=20),
                       description_raw="Python FastAPI job. jobs@example.org. <script>test</script>",
                       score_details_json=json.dumps({"matched_skills": ["Python", "FastAPI"]})))
        db.commit()

    def sessions():
        with Session(engine, expire_on_commit=False) as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, sessions)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        tab = browser.new_page(viewport={"width": 390, "height": 844})
        errors = []
        tab.on("pageerror", lambda error: errors.append(str(error)))
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.03)
            assert server.started
            tab.goto(url)
            expect(tab.locator(".job")).to_have_count(1)
            expect(tab.locator("#offline")).to_be_hidden()
            yield tab
            assert not errors
        finally:
            tab.close()
            server.should_exit = True
            thread.join(5)
            engine.dispose()


def test_jobs_filters_and_review(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator("#job-summary")).to_contain_text("0 posted in the last 7 days")
    page.select_option("#age", "168")
    page.click("#reset")
    page.select_option("#scope", "open")
    expect(page.locator(".job")).to_have_count(20)
    page.click("#next")
    expect(page.locator(".job")).to_have_count(3)
    page.fill("#search", "Team 0")
    expect(page.locator(".job")).to_have_count(1)
    page.click(".job")
    page.get_by_text("Job description", exact=True).click()
    expect(page.locator("dialog .pre")).to_contain_text("<script>test</script>")
    page.click("#build")
    expect(page.locator("#packet")).to_contain_text("CV evidence check")
    expect(page.locator("#packet")).to_contain_text("Shown in experience or projects")
    expect(page.locator("#packet")).to_contain_text("Listed without a work or project example")
    with page.expect_download() as download:
        page.locator("#packet a").first.click()
    assert len(PdfReader(download.value.path()).pages) == 1
    page.click("#manual")
    expect(page.locator("dialog")).to_be_hidden()
    page.click('nav a[href="#applications"]')
    expect(page.locator("#applications")).to_contain_text("1 recorded")
    page.once("dialog", lambda dialog: dialog.accept())
    page.click("[data-undo]")
    expect(page.locator("#applications")).to_contain_text("No applications yet")


def test_drafts_and_profiles(page):
    page.click(".job")
    page.click("#reach")
    page.click("#draft")
    expect(page.locator("#channel option")).to_have_count(3)
    page.fill("#body", "My reviewed message")
    page.click("#save")
    expect(page.locator("#notice")).to_have_text("Draft updated.")
    page.click("#gmail")
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.click('[data-confirm="SEND EMAIL"]')
    expect(page.locator("#body")).to_have_value("My reviewed message")
    page.click("#close")
    page.click('nav a[href="#cv"]')
    page.click("#profiles")
    page.click("#boards button")
    expect(page.locator("#copy")).to_contain_text("Post draft")


def test_profile_round_trip_and_confirmation(page):
    original = profile.load_profile()
    page.goto(page.url + "CV_Studio")
    page.click("#edit")
    page.click("#profile > button.primary")
    expect(page.locator("dialog")).to_be_hidden()
    assert profile.load_profile() == original
    page.click("#edit")
    page.get_by_text("Contact and summary").click()
    page.fill("#summary", "Updated profile")
    expect(page.locator("#verified")).not_to_be_checked()
    page.check("#verified")
    page.click("#profile > button.primary")
    expect(page.locator("dialog")).to_be_hidden()
    assert profile.load_profile() == dict(original, summary="Updated profile")


def test_live_mode_requires_consent_and_resets_on_changes(page):
    page.click("#run")
    expect(page.locator("#mode")).to_have_value("discover")
    page.select_option("#mode", "live")
    expect(page.locator("#estimate")).to_contain_text("0 saved jobs qualify")
    expect(page.locator("#begin")).to_be_disabled()
    page.check("#approve")
    expect(page.locator("#begin")).to_be_enabled()
    page.select_option("#window", "720")
    expect(page.locator("#estimate")).to_contain_text("1 saved job qualifies")
    expect(page.locator("#begin")).to_be_disabled()
    page.uncheck("#greenhouse")
    expect(page.locator("#estimate")).to_contain_text("0 saved jobs qualify")
    page.select_option("#mode", "preview")
    expect(page.locator("#approve")).not_to_be_checked()
    expect(page.locator("#estimate")).to_contain_text("1 saved job qualifies")


def test_edit_project_bullets_and_certification_keywords(page):
    original = profile.load_profile()
    page.click('nav a[href="#cv"]')
    page.click("#library")
    page.locator("summary").filter(has_text="Projects (").click()
    page.click('[data-add="projects"]')
    page.locator("#list-projects [data-key=name]").first.fill("Backend API")
    page.locator("#list-projects [data-key=tech]").first.fill("Python\nFastAPI")
    page.locator("#list-projects [data-key=highlights]").first.fill("Built APIs.\nAdded tests.")
    page.locator("summary").filter(has_text="Certifications (").click()
    page.click('[data-add="certifications"]')
    page.locator("#list-certifications [data-key=name]").first.fill("Platform certificate")
    page.locator("#list-certifications [data-key=tags]").first.fill("Python, SQL")
    page.check("#verified")
    page.click("#profile > button.primary")
    expect(page.locator("dialog")).to_be_hidden()
    updated = profile.load_profile()
    assert updated["projects"][0]["highlights"] == ["Built APIs.", "Added tests."]
    assert updated["certification_tags"] == {"Platform certificate": ["Python", "SQL"]}
    assert updated["certifications"] == ["Platform certificate", "Dev"]
    assert updated["answers"] == original["answers"] and updated["experience"] == original["experience"]
    page.fill("#jd", "Python FastAPI")
    page.click("#custom button")
    expect(page.locator("#output")).to_contain_text("Platform certificate")


def test_review_additions_only_merges_after_confirmation(page):
    original = profile.load_profile()
    draft = {
        "email": original["email"], "skills": {"Languages": ["Scala"]},
        "certifications": ["Scala foundations"],
        "projects": [{"name": "App", "highlights": ["Integrated Scala."]}],
    }
    profile.PROFILE_PATH.with_name("cv_import.json").write_text(json.dumps(draft))
    page.click('nav a[href="#cv"]')
    page.click("#review-import")
    expect(page.locator("#verified")).not_to_be_checked()
    page.click("#close")
    assert profile.load_profile() == original
    page.click("#review-import")
    page.check("#verified")
    page.click("#profile > button.primary")
    expect(page.locator("dialog")).to_be_hidden()
    expect(page.locator("#review-import")).to_have_count(0)
    updated = profile.load_profile()
    assert updated["verified"] and updated["answers"] == original["answers"]
    assert updated["projects"] == [dict(original["projects"][0], highlights=["Integrated Scala."])]
    assert updated["skills"]["Languages"] == original["skills"]["Languages"] + ["Scala"]
    page.fill("#jd", "Scala engineer")
    page.click("#custom button")
    expect(page.locator("#output")).to_contain_text("Scala foundations")


def test_reading_settings_reuses_yaml_without_stale_values(tmp_path, monkeypatch):
    path = tmp_path / "keywords.yaml"
    path.write_text("target_roles: [Engineer]")
    monkeypatch.setattr(config, "KEYWORDS_PATH", path)
    config.load_keywords()["target_roles"].clear()
    assert config.load_keywords()["target_roles"] == ["Engineer"]
    path.write_text("target_roles: [Designer]")
    assert config.load_keywords()["target_roles"] == ["Designer"]


def test_master_upload_and_unchanged_cv_download(page):
    from tests.test_master import document
    pdf = document(name="Alex Example")
    page.click('nav a[href="#cv"]')
    page.get_by_text("Choose master PDF", exact=True).click()
    page.set_input_files("#master-file", {"name": "source.pdf", "mimeType": "application/pdf", "buffer": pdf})
    page.click("#save-master")
    expect(page.locator("#cv")).to_contain_text("Master PDF · Skills only")
    page.fill("#jd", "Python and COBOL")
    page.click("#custom button")
    expect(page.locator("#output")).to_contain_text("Original PDF unchanged")
    expect(page.locator("#output")).to_contain_text("Kept all 13 links")
    expect(page.locator("#output")).not_to_contain_text("Fewer than two")
    with page.expect_download() as download:
        page.locator("#output a").first.click()
    assert download.value.path().read_bytes() == pdf
