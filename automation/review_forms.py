"""Prepare confirmed Greenhouse jobs for the owner in visible tabs. Never submit.

Run from the repository root with python -m automation.review_forms JOB_ID ...
Each job is reserved in Applications before any personal data is entered.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests
from playwright.sync_api import sync_playwright

from automation import ats_apply as forms
from backend import config
from backend.db import crud
from backend.db.session import SessionLocal
from backend.profile import Profile, load_profile
from backend.resume_tailor.studio import packet_for_job
from scheduler.runner import _claim, cycle_lock

ANSWERS = config.BASE_DIR / "data" / "form_answers"
logger = logging.getLogger(__name__)


def verified_target(job):
    if job.source != "greenhouse":
        raise forms.Review("Only Greenhouse is supported for this handoff")
    url = forms.portal_url(job)
    if not url:
        raise forms.Review("Unsupported employer link")
    parsed = urlsplit(url)
    if parsed.path == "/embed/job_app":
        query = parse_qs(parsed.query)
        board, token = query["for"][0], query["token"][0]
    else:
        board, segment, token = parsed.path.strip("/").split("/")
        if segment != "jobs":
            raise forms.Review("Unrecognized job URL")
    if (not re.fullmatch(r"[\w-]+", board) or board not in config.ats_companies().get("greenhouse", [])
            or token != job.external_id or not token.isdigit()):
        raise forms.Review("Check the employer and posting ID")
    response = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{token}",
                            timeout=15, allow_redirects=False)
    if response.status_code != 200:
        raise forms.Review(f"Posting unavailable (HTTP {response.status_code})")
    data = response.json()
    if (str(data["id"]) != token or data["title"] != job.title or
            data["location"]["name"].strip() != job.location.strip() or data["absolute_url"] != job.url):
        raise forms.Review("Posting changed. Refresh before preparing the application")
    return url


def scoped_profile(job, profile):
    """Do not reuse a company-specific answer on any other job or profile."""
    path = ANSWERS / f"{job.id}.json"
    if not path.is_file():
        return profile
    custom = json.loads(path.read_text(encoding="utf8"))
    for field in ("source", "external_id", "url", "company", "title", "location"):
        if custom.get(field) != getattr(job, field):
            raise forms.Review("Posting changed. Review job-specific answers")
    if custom.get("email") != profile["email"]:
        raise forms.Review("Profile has changed")
    return Profile.model_validate({
        **profile, "answers": {**profile["answers"], **custom["answers"]},
    }).model_dump()


def prepare(page, target, packet, profile, stopped):
    """Keep missing choices visible for manual completion. No submit or next button."""
    origin = "https://" + urlsplit(target).netloc

    def check():
        forms._guard(page, origin, stopped)
        if page.url.split("#")[0] != target:
            raise forms.Review("Posting redirected. Check the final destination")

    response = page.goto(target, wait_until="domcontentloaded", timeout=30000)
    if not response or not response.ok:
        raise forms.Review("Application form unavailable")
    form = page.locator("form#application-form")
    form.wait_for(state="visible", timeout=12000)
    check()
    state, remaining = set(), []
    forms._fill(form, packet, profile, check, state, review=remaining)
    check()
    for field in form.locator('input[aria-required=true], textarea[aria-required=true]').element_handles():
        info = forms._field_info(field)
        label = info["label"].strip(" *✱✳")
        if not field.is_visible() or info["type"] in ("checkbox", "radio", "file"):
            continue
        filled = bool(info["value"].strip())
        if info["combo"]:
            filled = field.evaluate("""el => !el.closest('[class*="select__control"]')
                ?.parentElement?.querySelector('input[required][aria-hidden=true]')""")
        if not filled and not any(label in note for note in remaining):
            remaining.append("Check " + label)
    for key in ("email", "resume"):
        if key not in state:
            remaining.append("Check " + key)
    return remaining


def reserve(db, job_id, profile, *, resume=False):
    job = crud.get_job(db, job_id)
    if not job or job.status != ("needs_review" if resume else "queued"):
        raise forms.Review("Requires a queued match without an earlier attempt")
    url = verified_target(job)
    facts = scoped_profile(job, profile)
    if resume:
        active = [a for a in job.applications if a.status != "not_submitted"]
        if len(active) != 1 or active[0].status != "pending_review" or not (
            active[0].platform_response_notes or ""
        ).startswith("Partial form. No automatic submission."):
            raise forms.Review("Only incomplete prefill sessions can be resumed")
        attempt = active[0]
    else:
        attempt = _claim(db, job)
    if attempt is None:
        raise forms.Review("Existing attempt found. Check Applications")
    if resume and attempt.resume_version and attempt.resume_version.pdf_path:
        cv = Path(attempt.resume_version.pdf_path)
        letter = cv.with_name(cv.name.replace("_cv_", "_letter_"))
        if not cv.is_file() or "_cv_" not in cv.name:
            raise forms.Review("Check the saved CV before resuming")
        packet = {"pdf_path": str(cv), "cover_letter_pdf_path": str(letter) if letter.is_file() else None}
        return url, packet, facts, attempt
    packet = packet_for_job(db, job, profile)
    attempt.resume_version_id = packet["resume_version_id"]
    attempt.platform_response_notes = "Reserved for manual completion. No automated submission."
    db.commit()
    return url, packet, facts, attempt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_ids", nargs="+", type=int)
    parser.add_argument("--resume-partial", action="store_true",
                        help="Reopen only failed handoffs after checking no application was submitted")
    args = parser.parse_args()
    profile = load_profile()
    if not profile["verified"] or config.AUTOMATION_DRY_RUN:
        raise SystemExit("Confirm your profile and enable live mode first.")
    with sync_playwright() as pw:
        context = forms.open_context(pw, directory=config.BASE_DIR / "browser_profiles" / "manual-review")
        with SessionLocal() as db:
            tasks = {}
            with cycle_lock().acquire(timeout=120):
                for job_id in dict.fromkeys(args.job_ids):
                    try:
                        tasks[job_id] = reserve(db, job_id, profile, resume=args.resume_partial)
                    except Exception as exc:
                        db.rollback()
                        print(job_id, "not opened", str(exc) if isinstance(exc, forms.Review) else type(exc).__name__, flush=True)
            pages = []
            for job_id, (url, packet, facts, attempt) in tasks.items():
                page = context.new_page()
                pages.append(page)
                try:
                    remaining = prepare(page, url, packet, facts, lambda: load_profile() != profile)
                    note = "Complete manually in the browser. No automatic submission. " + " · ".join(remaining)
                except Exception as exc:
                    reason = str(exc) if isinstance(exc, forms.Review) else type(exc).__name__
                    logger.warning("Manual handoff for job %s needs review (%s)", job_id, type(exc).__name__)
                    note = "Partial form. No automatic submission. " + reason
                attempt.platform_response_notes = note
                db.commit()
                print(job_id, note.encode("ascii", "replace").decode(), flush=True)
            if pages:
                for blank in list(context.pages):
                    if blank not in pages and blank.url == "about:blank":
                        blank.close()
                print("Ready for review. Close the prepared tabs when finished.", flush=True)
        while any(not page.is_closed() for page in pages):
            try:
                next(page for page in pages if not page.is_closed()).wait_for_timeout(1000)
            except Exception:
                if not context.pages:
                    break
        context.close()


if __name__ == "__main__":
    main()
