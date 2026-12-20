"""Shared discovery, matching, preparation and application pipeline.

The standalone CLI is discovery-only. Start live sessions from the local API
so a stop command and a browser share exactly one process.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Literal

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select, update
from sqlalchemy.exc import OperationalError

from automation import ats_apply
from backend import config
from backend.db import crud
from backend.db.models import AgentRun, AgentStep, Application, Job, JobStatus, utcnow
from backend.db.session import DB_PATH, SessionLocal, init_db
from backend.profile import load_profile
from backend.resume_tailor.studio import packet_for_job
from backend.routers.settings import effective_settings
from backend.scoring.matching import rank_jobs
from backend.scrapers.ats_boards_scraper import run_ats_scrape
from backend.scrapers.web_boards_scraper import run_web_scrape

logger = logging.getLogger("jobctl.worker")


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["discover", "preview", "live"] = "discover"
    continuous: bool = True
    max_age_hours: int = Field(168, ge=0, le=87600)
    include_undated: bool = False
    platforms: list[Literal["greenhouse", "lever", "ashby", "workday"]] = Field(
        default_factory=lambda: list(ats_apply.PORTALS))
    cap: int = Field(default_factory=lambda: max(1, min(config.MAX_APPLICATIONS_PER_RUN, 100)), ge=1, le=100)
    confirm: bool = False
    remember: bool = False


def validate_start(options):
    if options.remember and not (options.mode == "live" and options.continuous):
        raise ValueError("Only approved continuous live sessions can resume on launch.")
    if options.mode == "live":
        if config.AUTOMATION_DRY_RUN or not options.confirm:
            raise ValueError("Live mode requires AUTOMATION_DRY_RUN=false and explicit submission approval.")
        if not options.platforms:
            raise ValueError("Select at least one supported portal.")
    if options.mode != "discover" and not load_profile().get("verified"):
        raise ValueError("Confirm your details in My CV before preparing applications.")


def _owner(profile):
    identity = [profile.get("email", "").strip().casefold(), profile.get("name", "").strip().casefold()]
    if not all(identity) or not profile.get("verified"):
        raise ValueError("A verified applicant is required.")
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def save_session(db, options=None):
    """Store only explicit, revocable approval in the local application database."""
    value = None
    if options is not None and options.remember:
        validate_start(options)
        value = {"owner": _owner(load_profile()), "options": options.model_dump()}
    crud.set_setting(db, "continuous_session", value)
    db.commit()


def restore_session(db, coordinator):
    """Only jobctl.py may opt into restoration. Never let tests or imports arm a worker."""
    saved = crud.get_setting(db, "continuous_session")
    if not saved:
        return False
    try:
        opts = Options.model_validate(saved["options"])
        if not opts.remember or saved["owner"] != _owner(load_profile()):
            raise ValueError("Saved owner or opt-in no longer matches")
        validate_start(opts)
        coordinator.start(opts)
        return True
    except (KeyError, OSError, TypeError, ValueError):
        logger.warning("Previous auto-apply approval no longer valid. Review profile and settings.")
        save_session(db)
        return False


def cycle_lock():
    return FileLock(str(Path(DB_PATH).expanduser().resolve()) + ".lock", timeout=0)


def _claim(db, job):
    """Reserve before any external side effect. Crashes leave a review record."""
    existing = select(Application.id).where(Application.job_id == job.id,
                                            Application.status != "not_submitted").exists()
    changed = db.execute(update(Job).where(
        Job.id == job.id, Job.status == JobStatus.QUEUED, ~existing
    ).values(status=JobStatus.NEEDS_REVIEW))
    if changed.rowcount != 1:
        db.rollback()
        return None
    attempt = crud.create_application(
        db, job_id=job.id, platform_response_notes="Interrupted or in progress. Verify before retrying."
    )
    db.commit()
    return attempt


def application_candidates(options, settings, *, cycle_start):
    """Share eligibility rules. Only the pre-search estimate omits source revalidation."""
    sources = [p for p in options.platforms if settings["platform_toggles"].get(p)]
    stmt = select(Job).where(
        Job.status == JobStatus.QUEUED, Job.fit_score >= settings["score_threshold"],
        ~Job.applications.any(Application.status != "not_submitted"),
    )
    if options.mode == "live":
        stmt = stmt.where(Job.source.in_(sources))
        if cycle_start is not None:
            stmt = stmt.where(Job.last_seen_at >= cycle_start)
    else:
        stmt = stmt.where(~Job.resume_versions.any())
    stmt = stmt.order_by(Job.fit_score.desc(), Job.posted_at.desc(), Job.id.desc())
    now = utcnow()
    window = Job.posted_at <= now
    if options.max_age_hours:
        window &= Job.posted_at >= now - dt.timedelta(hours=options.max_age_hours)
    stmt = stmt.where(or_(window, Job.posted_at.is_(None)) if options.include_undated else window)
    return stmt


def _wait_for_verification(db, pages, totals, stopped, report):
    """Leave challenges to the applicant. Observe receipts without clicking or reading codes."""
    while pages and not stopped():
        for entry in pages[:]:
            page, attempt, job, deadline = entry
            try:
                if page.is_closed() or time.monotonic() >= deadline:
                    attempt.platform_response_notes = "Verification window closed. Check your email and employer portal before retrying."
                elif ats_apply.verified_receipt(page, job):
                    job.status = JobStatus.APPLIED
                    attempt.status = "submitted"
                    attempt.submitted_at = utcnow()
                    attempt.platform_response_notes = "Employer confirmed receipt after verification."
                    totals["submitted"] += 1
                    totals["review"] -= 1
                else:
                    continue
            except Exception:
                attempt.platform_response_notes = "Unable to verify receipt. Check the employer portal."
            pages.remove(entry)
            db.commit()
            report(job.source, {"job_id": job.id, "result": attempt.platform_response_notes})
        if pages:
            time.sleep(1)


def _applications(db, options, settings, stopped, report, cycle_start):
    validate_start(options)
    if options.mode == "live" and cycle_start is None:
        raise ValueError("Live mode requires a fresh source check.")
    profile = load_profile()
    totals = {"prepared": 0, "submitted": 0, "review": 0, "eligible": 0}
    stmt = application_candidates(options, settings, cycle_start=cycle_start)
    jobs = db.scalars(stmt.limit(options.cap)).all()
    totals["eligible"] = len(jobs)
    rank_letter = bool(config.LOCAL_LETTER_RANKING and profile.get("master_cv")
                       and config.active_provider_name() == "ollama")
    with ExitStack() as stack:
        context = None
        verification = []
        for job in jobs:
            if stopped():
                break
            if load_profile() != profile:
                raise ValueError("Profile changed. Restart with the new details.")
            report("preparation", {"job_id": job.id, "title": job.title, "company": job.company})
            live = options.mode == "live"
            attempt = _claim(db, job) if live else None
            if live and attempt is None:
                continue
            page = None
            try:
                packet = packet_for_job(db, job, profile, use_ai=rank_letter)
                if rank_letter:
                    # Do not retry an unavailable model on every job in this batch.
                    rank_letter = packet["ranked_by_model"]
                    report("letter", {"job_id": job.id, "method": packet["method"]})
                totals["prepared"] += 1
                if not live:
                    report("preview", {"job_id": job.id, "resume_id": packet["resume_version_id"]})
                    continue
                attempt.resume_version_id = packet["resume_version_id"]
                db.commit()
                if stopped() or not ats_apply.portal_url(job):
                    raise ats_apply.Review("Stopped or unsupported application link")
                if context is None:
                    from playwright.sync_api import sync_playwright
                    pw = stack.enter_context(sync_playwright())
                    context = ats_apply.open_context(pw)
                    stack.callback(context.close)
                report(job.source, {"job_id": job.id, "stage": "checking form"})
                page = context.new_page()
                def cancelled():
                    return stopped() or load_profile() != profile
                note = ats_apply.submit(page, job, packet, profile, cancelled)
                attempt.status = "submitted"
                job.status = JobStatus.APPLIED
                totals["submitted"] += 1
            except ats_apply.Verification as exc:
                note = str(exc)
                verification.append((page, attempt, job, time.monotonic() + 600))
                page = None
            except ats_apply.Review as exc:
                note = str(exc)
            except Exception as exc:
                db.rollback()
                note = f"{type(exc).__name__}. Check the posting and application history manually."
                logger.warning("Job %s requires review (%s)", job.id, type(exc).__name__)
            finally:
                if page is not None:
                    try:
                        page.close()
                    except Exception:
                        pass
            if attempt:
                attempt.platform_response_notes = note
                if attempt.status == "submitted":
                    attempt.submitted_at = utcnow()
                else:
                    totals["review"] += 1
                db.commit()
            else:
                totals["review"] += 1
            report(job.source, {"job_id": job.id, "result": note})
        if verification:
            report("verification", {"message": "Complete verification in the open employer tabs within 10 minutes."})
            _wait_for_verification(db, verification, totals, stopped, report)
    return totals


def _drafts(db, cfg, stopped):
    from backend.routers.outreach import generate_outreach_for_job

    count = 0
    for job in crud.list_jobs(db, statuses=cfg["generate_for_status"], limit=500):
        if stopped() or count >= cfg["max_per_cycle"]:
            break
        if not crud.list_outreach_drafts(db, job.id):
            generate_outreach_for_job(db, job)
            count += 1
    return {"drafted": count}


def run_pipeline_cycle(db=None, *, options=None, stopped=lambda: False, progress=None):
    options = options or Options(continuous=False)
    validate_start(options)
    with ExitStack() as stack:
        stack.enter_context(cycle_lock())
        if db is None:
            db = stack.enter_context(SessionLocal())
        db.execute(update(AgentRun).where(AgentRun.status == "running", AgentRun.graph_name.like("worker/%"))
                   .values(status="interrupted", finished_at=utcnow()))
        run = AgentRun(graph_name=f"worker/{options.mode}")
        db.add(run)
        db.commit()
        summary = {"run_id": run.id}

        def report(name, result):
            if progress:
                progress(name, result)
            logger.info("Run %s %s %s", run.id, name, result)
            db.add(AgentStep(run_id=run.id, node_name=name, output_json=json.dumps(result)))
            db.commit()

        def stage(name, fn):
            if stopped():
                return
            report(name, {"status": "started"})
            summary[name] = fn()
            report(name, summary[name])

        try:
            settings = effective_settings(db)
            platforms = settings["platform_toggles"]
            sources = settings["source_toggles"]
            stage("company boards", lambda: run_ats_scrape(
                db, {**platforms, **sources}, stopped=stopped, progress=report))
            if platforms.get("web_boards", True):
                stage("web boards", lambda: run_web_scrape(db, sources, stopped=stopped, progress=report))
            stage("matching", lambda: rank_jobs(db, refresh=True, stopped=stopped,
                                                 seen_since=run.started_at if options.mode == "live" else None))
            if options.mode != "discover":
                stage("applications", lambda: _applications(db, options, settings, stopped, report, run.started_at))
            cfg = config.outreach_settings()
            if cfg["enabled"] and load_profile()["verified"]:
                stage("outreach drafts", lambda: _drafts(db, cfg, stopped))
            run.status = "stopped" if stopped() else "success"
        except Exception as exc:
            db.rollback()
            run.status = "failed"
            report("failed", {"error": type(exc).__name__})
            raise
        finally:
            run.finished_at = utcnow()
            db.commit()
    return summary


def _interval():
    with SessionLocal() as db:
        return max(1, int(effective_settings(db)["run_interval_minutes"]))


class Worker:
    """One coordinator per local API. Restoration requires explicit opt-in."""
    def __init__(self):
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.thread = None
        self.state = {"stage": "idle", "mode": "off"}

    def status(self):
        with self.lock:
            running = self.thread is not None and self.thread.is_alive()
            return dict(self.state, running=running, stopping=running and self.cancel.is_set())

    def start(self, options):
        with self.lock:
            if self.status()["running"]:
                raise ValueError("A worker is already running.")
            validate_start(options)
            self.cancel.clear()
            self.owner = _owner(load_profile()) if options.mode == "live" else None
            self.state = dict(mode=options.mode, stage="starting", options=options.model_dump(exclude={"confirm"}))
            self.thread = threading.Thread(target=self._loop, args=(options,), name="jobctl-worker", daemon=True)
            self.thread.start()
            return self.status()

    def stop(self):
        self.cancel.set()
        return self.status()

    def _progress(self, name, result):
        with self.lock:
            self.state.update(stage=name, latest=result, updated_at=utcnow().isoformat(), next_run=None)

    def _loop(self, options):
        while not self.cancel.is_set():
            try:
                if options.mode == "live" and self.owner != _owner(load_profile()):
                    raise ValueError("Applicant identity changed. Start a new session.")
                result = run_pipeline_cycle(options=options, stopped=self.cancel.is_set, progress=self._progress)
                with self.lock:
                    self.state["last_cycle"] = result
                if not options.continuous:
                    break
                minutes = _interval()
                with self.lock:
                    self.state.update(stage="waiting", next_run=(utcnow() + dt.timedelta(minutes=minutes)).isoformat())
                self.cancel.wait(minutes * 60)
            except (Timeout, OperationalError) as exc:
                self._progress("blocked", {"message": "Database busy or unavailable.", "error": type(exc).__name__})
                if not options.continuous:
                    return
                with self.lock:
                    self.state.update(stage="retrying", next_run=(utcnow() + dt.timedelta(minutes=5)).isoformat())
                self.cancel.wait(300)
            except Exception as exc:
                logger.exception("Worker stopped after %s", type(exc).__name__)
                self._progress("failed", {"error": type(exc).__name__, "message": "Check the server log and restart."})
                return
        self._progress("stopped" if self.cancel.is_set() else "finished", {})


worker = Worker()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    init_db()
    worker.start(Options(continuous=not args.once))
    try:
        while worker.thread.is_alive():
            worker.thread.join(1)
    except KeyboardInterrupt:
        worker.stop()
        worker.thread.join()
    if worker.status()["stage"] in ("failed", "blocked"):
        raise SystemExit(1)
