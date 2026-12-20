"""Applications API — history of submitted / attempted applications.

GET /applications          -> list (joined with job title/company/platform)
GET /applications/{id}     -> one application with parsed custom answers
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Literal

from pydantic import BaseModel
from sqlalchemy import func, select, update

from fastapi import APIRouter, Depends, HTTPException
from filelock import Timeout
from sqlalchemy.orm import Session

from backend.db import crud
from backend.db.models import Application, ResumeVersion
from backend.db.session import get_db

router = APIRouter(prefix="/applications", tags=["applications"])


def _application_to_dict(app: Application) -> Dict[str, Any]:
    job = app.job
    answers: Optional[Dict[str, Any]] = None
    if app.custom_answers_json:
        try:
            answers = json.loads(app.custom_answers_json)
        except json.JSONDecodeError:
            answers = None
    return {
        "id": app.id,
        "job_id": app.job_id,
        "title": job.title if job else None,
        "company": job.company if job else None,
        "platform": job.source if job else None,
        "url": job.url if job else None,
        "fit_score": job.fit_score if job else None,
        "status": app.status,
        "submitted_at": app.submitted_at.isoformat() if app.submitted_at else None,
        "resume_version_id": app.resume_version_id,
        "platform_response_notes": app.platform_response_notes,
        "custom_answers": answers,
    }


@router.get("")
def list_applications(db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    rows = [_application_to_dict(a) for a in crud.list_applications(db)]
    pending = [row["job_id"] for row in rows if row["status"] == "pending_review"]
    if pending:
        latest = dict(db.execute(
            select(ResumeVersion.job_id, func.max(ResumeVersion.id))
            .where(ResumeVersion.job_id.in_(pending), ResumeVersion.pdf_path.is_not(None))
            .group_by(ResumeVersion.job_id)
        ).all())
        for row in rows:
            version = latest.get(row["job_id"])
            if row["status"] == "pending_review" and version and version != row["resume_version_id"]:
                row["latest_draft_id"] = version
    return rows


@router.get("/{app_id}")
def get_application(app_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    app = db.get(Application, app_id)
    if app is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return _application_to_dict(app)



class Resolution(BaseModel):
    decision: Literal["submitted", "retry", "skip"]
    verified_on_portal: Literal[True]


@router.post("/{app_id}/resolve")
def resolve(app_id: int, payload: Resolution, db: Session = Depends(get_db)):
    """Keep the failed attempt and only allow a retry after explicit reconciliation."""
    from scheduler.runner import worker, cycle_lock
    state = worker.status()
    if state["running"] and state["stage"] != "waiting":
        raise HTTPException(409, "Wait until this search finishes before reconciling applications.")
    try:
        with cycle_lock():
            return _resolve_review(db, app_id, payload)
    except Timeout as exc:
        raise HTTPException(409, "The search is busy. Try again after this cycle.") from exc


def _resolve_review(db, app_id, payload):
    attempt = db.get(Application, app_id)
    if attempt is None:
        raise HTTPException(404, "Application not found")
    job = attempt.job
    if job.status != "needs_review" or any(a.status == "submitted" for a in job.applications):
        raise HTTPException(409, "This job is no longer awaiting review.")
    note = f"Owner verified {payload.decision}. " + (attempt.platform_response_notes or "")
    changed = db.execute(
        update(Application).where(Application.id == app_id, Application.status == "pending_review")
        .values(status="submitted" if payload.decision == "submitted" else "not_submitted",
                platform_response_notes=note)
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "This attempt has already been reviewed.")
    job.status = {"submitted": "applied", "retry": "new", "skip": "skipped"}[payload.decision]
    db.commit()
    return _application_to_dict(attempt)
