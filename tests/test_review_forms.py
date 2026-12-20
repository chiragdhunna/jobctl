"""Employer form handoffs use local fixtures only. No contact data or form posts leave the test."""
import json
from unittest.mock import Mock

import pytest
from playwright.sync_api import Error, sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from automation import ats_apply, review_forms
from backend import profile
from backend.db.models import Application, Base, Job
from backend.resume_tailor import studio
from scheduler import runner


@pytest.fixture()
def job():
    return Job(source="greenhouse", status="queued", external_id="123", company="Sample Job Board",
               title="Python Developer", url="https://sample.example/jobs/123", location="India",
               fit_score=90, description_raw="Python and SQL projects")


@pytest.fixture()
def facts():
    return profile.Profile(verified=True, name="Alex Example", first_name="Alex",
                           email="alex@example.org", country="India", city="Test City",
                           location="Test City, State, India",
                           skills={"Languages": ["Python", "SQL"]}).model_dump()


@pytest.fixture()
def board(monkeypatch, job, tmp_path):
    monkeypatch.setattr(review_forms, "ANSWERS", tmp_path)
    monkeypatch.setattr(studio, "RESUME_DIR", tmp_path / "resumes")
    monkeypatch.setattr(review_forms.config, "ats_companies", lambda: {"greenhouse": ["sample"]})
    response = Mock(status_code=200)
    response.json.return_value = dict(id=123, title=job.title, location={"name": job.location},
                                     absolute_url=job.url)
    monkeypatch.setattr(review_forms.requests, "get", Mock(return_value=response))
    return response


def test_manual_reservation_excludes_job_from_auto_apply(job, facts, board, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'review.db'}")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add(job)
        db.commit()
        target, packet, _, attempt = review_forms.reserve(db, job.id, facts)
        assert target == "https://job-boards.greenhouse.io/embed/job_app?for=sample&token=123"
        assert job.status == "needs_review"
        assert attempt.status == "pending_review"
        assert runner._claim(db, job) is None
        with pytest.raises(ats_apply.Review):
            review_forms.reserve(db, job.id, facts)
        with pytest.raises(ats_apply.Review):
            review_forms.reserve(db, job.id, facts, resume=True)
        attempt.platform_response_notes = "Partial form. No automatic submission. Connection interrupted"
        db.commit()
        _, again, _, resumed = review_forms.reserve(db, job.id, facts, resume=True)
        assert resumed.id == attempt.id
        assert again["pdf_path"] == packet["pdf_path"]
        assert db.query(Application).count() == 1
    engine.dispose()


def test_closed_or_replaced_postings_rejected(job, board):
    board.status_code = 404
    with pytest.raises(ats_apply.Review, match="unavailable"):
        review_forms.verified_target(job)
    board.status_code = 200
    board.json.return_value["title"] = "Different position"
    with pytest.raises(ats_apply.Review, match="changed"):
        review_forms.verified_target(job)


def test_scoped_answers_never_reused(job, board, facts, tmp_path):
    job.id = 7
    fields = {k:getattr(job, k) for k in ("source", "external_id", "url", "company", "title", "location")}
    (tmp_path / "7.json").write_text(json.dumps({
        **fields, "email": facts["email"], "answers": {"Preferred Name": "Alex"}
    }))
    assert not facts["answers"]
    assert review_forms.scoped_profile(job, facts)["answers"]["Preferred Name"] == "Alex"
    with pytest.raises(ats_apply.Review):
        review_forms.scoped_profile(job, dict(facts, email="different@example.org"))
    job.location = "Another country"
    with pytest.raises(ats_apply.Review):
        review_forms.scoped_profile(job, facts)
    job.id = 8
    assert review_forms.scoped_profile(job, facts)["answers"] == {}


def test_prefill_leaves_decisions_and_submit_to_owner(tmp_path, facts):
    html = """
    <form id="application-form" onsubmit="event.preventDefault(); document.title='Sent'">
      <input aria-label="First Name" aria-required="true">
      <input aria-label="Email" type=text aria-required=true>
      <input role=combobox id=country aria-label="Country" aria-required=true>
      <div role=option onclick="document.querySelector('#country').value='India'">India +91</div>
      <input type=file id=resume>
      <input type=file id=cover_letter>
      <input aria-label="Gender Identity" aria-required=true>
      <input aria-label="Sign the NDA" aria-required=true>
      <input type=checkbox aria-label="I Agree" required>
      <button type=submit>Submit application</button>
    </form>
    <div class="grecaptcha-badge"><iframe title="reCAPTCHA"
      src="https://www.recaptcha.net/recaptcha/enterprise/anchor?x=1&size=invisible"></iframe></div>
    """
    cv, letter = tmp_path / "cv.pdf", tmp_path / "letter.pdf"
    for f in (cv, letter):
        f.write_bytes(b"%PDF-1.4")
    packet = {"pdf_path": str(cv), "cover_letter_pdf_path": str(letter)}
    facts["answers"] = {"Gender Identity": "Unapproved choice", "Sign the NDA": "Signature"}
    target = "https://job-boards.greenhouse.io/sample/jobs/123"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Install Chromium first")
            raise
        page = browser.new_page(offline=True, service_workers="block")
        page.route("**/*", lambda r: r.fulfill(content_type="text/html", body=html if r.request.url==target else ""))
        try:
            remaining = review_forms.prepare(page, target, packet, facts, lambda: False)
            assert page.locator("#country").input_value() == "India"
            assert page.get_by_label("Email").input_value() == facts["email"]
            assert page.locator("#resume").input_value().endswith("cv.pdf")
            assert page.locator("#cover_letter").input_value().endswith("letter.pdf")
            assert page.get_by_label("Gender Identity").input_value() == ""
            assert page.get_by_label("Sign the NDA").input_value() == ""
            assert not page.get_by_label("I Agree").is_checked()
            assert len(remaining) == 3 and not page.title()
            page.set_content('<iframe title="reCAPTCHA challenge"></iframe>')
            with pytest.raises(ats_apply.Review, match="verification"):
                ats_apply._guard(page, "https://job-boards.greenhouse.io", lambda: False)
        finally:
            browser.close()
