"""Local controls for the coordinator and manual posting handoffs."""
from __future__ import annotations

import datetime as dt
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from automation.ats_apply import PORTALS
from backend import config
from backend.db import crud
from backend.db.models import Job, JobStatus, utcnow
from backend.db.session import get_db
from backend.profile import load_profile
from backend.routers.settings import effective_settings
from backend.scoring.matching import rank_jobs
from backend.scrapers.base import posting_time
from scheduler.runner import Options, application_candidates, save_session, worker

router = APIRouter(prefix="/worker", tags=["worker"])


@router.get("")
def overview(db: Session = Depends(get_db), brief: bool = False):
    settings = effective_settings(db)
    companies = config.ats_companies()
    counts = dict(db.execute(select(Job.status, func.count(Job.id)).group_by(Job.status)).all())
    now = utcnow()
    recent = db.scalar(select(func.count()).select_from(Job).where(
        Job.status == JobStatus.QUEUED, Job.fit_score >= settings["score_threshold"],
        Job.posted_at.between(now - dt.timedelta(days=7), now),
    ))
    return {
        "recent_matches": recent,
        **worker.status(), "counts": counts, "threshold": settings["score_threshold"],
        "interval": settings["run_interval_minutes"], "cap": Options().cap,
        "verified": load_profile()["verified"], "dry_run": config.AUTOMATION_DRY_RUN,
        **({} if brief else {"roles": config.target_roles(), "locations": config.target_locations()}),
        "portals": [key for key in PORTALS if settings["platform_toggles"].get(key)
                    and companies.get(key)],
    }


@router.post("/estimate")
def estimate(payload: Options, db: Session = Depends(get_db)):
    """Count existing matches only. No external calls, worker start or reservations."""
    if payload.mode == "discover":
        raise HTTPException(422, "Search-only mode has no application batch.")
    stmt = application_candidates(payload, effective_settings(db), cycle_start=None)
    count = db.scalar(select(func.count()).select_from(
        stmt.with_only_columns(Job.id).order_by(None).subquery()
    ))
    return {"eligible": count, "batch": min(count, payload.cap)}


@router.post("/start")
def start(payload: Options, request: Request, db: Session = Depends(get_db)):
    if payload.mode == "live":
        local = ("127.0.0.1", "localhost", "::1")
        if (not request.client or request.client.host not in local or
                request.url.hostname not in local or
                request.headers.get("origin") not in (None, str(request.base_url).rstrip("/"))):
            raise HTTPException(403, "Use the local dashboard or a loopback CLI to start live mode.")
        if not any(config.ats_companies().get(key) for key in payload.platforms):
            raise HTTPException(422, "No selected board has employer configuration.")
    try:
        with worker.lock:
            if worker.status()["running"]:
                raise ValueError("A worker is already running.")
            if payload.remember:
                save_session(db, payload)
            elif crud.get_setting(db, "continuous_session"):
                save_session(db)
            return worker.start(payload)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/stop")
def stop(db: Session = Depends(get_db)):
    with worker.lock:
        result = worker.stop()
        save_session(db)
        return result


class Posting(BaseModel):
    url: HttpUrl
    title: str = Field(min_length=1, max_length=250)
    company: str = Field(min_length=1, max_length=250)
    location: str = Field(max_length=250)
    description: str = Field(min_length=1, max_length=100_000)
    posted: dt.date | None = None


@router.post("/import")
def import_job(payload: Posting, db: Session = Depends(get_db)):
    url = str(payload.url)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password:
        raise HTTPException(422, "Use a public HTTPS job posting link.")
    host = parts.hostname or ""
    source = "manual"
    for name in ("linkedin", "indeed", "naukri", "instahyre"):
        if host == name + ".com" or host.endswith("." + name + ".com"):
            source = name
    job, created = crud.upsert_job(
        db, source=source, external_id=None, title=payload.title, company=payload.company,
        url=url, location=payload.location, description_raw=payload.description,
        posted_at=posting_time(payload.posted),
    )
    db.commit()
    rank_jobs(db)
    return {"job_id": job.id, "created": created, "score": job.fit_score, "status": job.status}
