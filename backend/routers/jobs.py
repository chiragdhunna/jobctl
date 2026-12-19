"""Jobs API.

GET  /jobs               -> list jobs (filter by status / source)
GET  /jobs/{id}          -> one job (with score details + resume versions)
POST /jobs/scrape        -> run the ATS board scrape now (respects platform toggles)
POST /jobs/{id}/status   -> manual override (approve -> queued, skip -> skipped, ...)
"""

from __future__ import annotations

import datetime as dt
import json

from sqlalchemy import or_, select
from sqlalchemy.orm import defer
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.answer_generator.gemini_answers import generate_answers
from backend.db import crud
from backend.db.models import Job, JobStatus, ResumeVersion, utcnow
from backend.db.session import get_db
from backend.llm.client import LLMError
from backend.resume_tailor.studio import packet_for_job
from backend.routers.settings import effective_settings
from backend.scoring.gemini_scorer import score_and_store
from backend.scrapers.ats_boards_scraper import run_ats_scrape

import os
from pathlib import Path

router = APIRouter(prefix="/jobs", tags=["jobs"])


def job_to_dict(job: Job, *, include_description: bool = False) -> Dict[str, Any]:
    details = None
    if job.score_details_json:
        try:
            details = json.loads(job.score_details_json)
        except json.JSONDecodeError:
            details = None
    data: Dict[str, Any] = {
        "id": job.id,
        "source": job.source,
        "external_id": job.external_id,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "url": job.url,
        "salary_range": job.salary_range,
        "posted_at": job.posted_at.isoformat() if job.posted_at else None,
        "discovered_at": job.discovered_at.isoformat() if job.discovered_at else None,
        "fit_score": job.fit_score,
        "score_details": details,
        "status": job.status,
    }
    if include_description:
        data["description_raw"] = job.description_raw
    return data


class StatusUpdate(BaseModel):
    status: str


class AnswersRequest(BaseModel):
    questions: Optional[List[str]] = None
    max_words: int = 150


@router.get("")
def list_jobs(
    status: Optional[str] = Query(default=None),
    source: Optional[str] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=5000),
    db: Session = Depends(get_db),
) -> List[Dict[str, Any]]:
    jobs = crud.list_jobs(
        db,
        statuses=[status] if status else None,
        sources=[source] if source else None,
        limit=limit,
    )
    return [job_to_dict(j) for j in jobs]


@router.post("/scrape")
def scrape_now(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Scrape ATS boards + web-wide job boards now."""
    from backend.scrapers.web_boards_scraper import run_web_scrape

    settings = effective_settings(db)
    toggles = settings["platform_toggles"]
    source_toggles = settings.get("source_toggles", {})
    summary = run_ats_scrape(db, platform_toggles={**toggles, **source_toggles})
    if toggles.get("web_boards", True):
        summary.update(run_web_scrape(db, source_toggles=source_toggles))
    return {"summary": summary}


@router.get("/recommended")
def recommended_jobs(
    min_score: Optional[float] = Query(default=None, ge=0, le=100),
    max_age_hours: int = Query(0, ge=0, le=87600),
    include_undated: bool = Query(True),
    search: str = Query("", max_length=200),
    scope: Literal["matches", "open", "skipped"] | None = None,
    offset: int = Query(0, ge=0),
    include_done: bool = Query(default=False, description="Include applied/skipped jobs"),
    source: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> List[Dict[str, Any]]:
    """Scored jobs, best fit first — the jobs worth applying to next.

    A job is flagged `recommended` when its score meets the threshold.
    """
    threshold = float(effective_settings(db)["score_threshold"])
    latest_pdf = (select(ResumeVersion.id).where(
        ResumeVersion.job_id == Job.id, ResumeVersion.pdf_path.is_not(None)
    ).order_by(ResumeVersion.id.desc()).limit(1).scalar_subquery())
    stmt = select(Job, latest_pdf).options(defer(Job.description_raw)).where(Job.fit_score.is_not(None))
    if source:
        stmt = stmt.where(Job.source == source)
    if search.strip():
        stmt = stmt.where(or_(Job.title.icontains(search.strip(), autoescape=True),
                              Job.company.icontains(search.strip(), autoescape=True)))
    if scope == "matches":
        stmt = stmt.where(Job.status == JobStatus.QUEUED, Job.fit_score >= threshold)
    elif scope == "open":
        stmt = stmt.where(Job.status.in_([JobStatus.QUEUED, JobStatus.SCORED]))
    elif scope == "skipped":
        stmt = stmt.where(Job.status == JobStatus.SKIPPED)
    elif not include_done:
        stmt = stmt.where(~Job.status.in_([JobStatus.APPLIED, JobStatus.SKIPPED, JobStatus.FAILED]))
    if min_score is not None:
        stmt = stmt.where(Job.fit_score >= min_score)
    now = utcnow()
    dates = Job.posted_at <= now
    if max_age_hours:
        dates &= Job.posted_at >= now - dt.timedelta(hours=max_age_hours)
    stmt = stmt.where(or_(dates, Job.posted_at.is_(None)) if include_undated else dates)
    stmt = stmt.order_by(Job.fit_score.desc(), Job.posted_at.desc(), Job.id.desc()).offset(offset).limit(limit)
    out = []
    for j, rv in db.execute(stmt):
        row = job_to_dict(j)
        eligible = (row["score_details"] or {}).get("eligible", True)
        out.append(dict(row, resume_version_id=rv, recommended=j.fit_score >= threshold and eligible))
    return out


class MarkAppliedRequest(BaseModel):
    note: Optional[str] = None


@router.post("/{job_id}/mark-applied")
def mark_applied(
    job_id: int,
    payload: MarkAppliedRequest = Body(default=None),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Record that the owner applied to this job manually."""
    job = crud.get_job(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if any(a.status == "pending_review" for a in job.applications):
        raise HTTPException(409, "Resolve the pending attempt in Applications.")
    if any(a.status == "submitted" for a in job.applications):
        return job_to_dict(job)
    payload = payload or MarkAppliedRequest()
    rv = crud.latest_resume_version(db, job_id)
    notes = "Marked applied manually by owner"
    if payload.note:
        notes += f": {payload.note}"
    crud.create_application(
        db,
        job_id=job_id,
        resume_version_id=(rv.id if rv else None),
        status="submitted",
        platform_response_notes=notes,
    )
    crud.set_job_status(db, job, JobStatus.APPLIED)
    db.commit()
    return job_to_dict(job)


@router.post("/{job_id}/unmark-applied")
def unmark_applied(job_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Undo an accidental mark-applied: delete the manual record, restore status."""
    from backend.db.models import Application

    job = crud.get_job(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    removed = 0
    for app in list(job.applications):
        if app.platform_response_notes and app.platform_response_notes.startswith(
            "Marked applied manually"
        ):
            db.delete(app)
            removed += 1
    if not removed:
        raise HTTPException(409, "Only a manual mark can be undone.")
    new_status = JobStatus.SCORED if job.fit_score is not None else JobStatus.NEW
    crud.set_job_status(db, job, new_status)
    db.commit()
    data = job_to_dict(job)
    data["removed_manual_records"] = removed
    return data


@router.post("/score")
def score_all_new(refresh: bool = False, db: Session = Depends(get_db)) -> Dict[str, Any]:
    from backend.scoring.matching import rank_jobs
    return rank_jobs(db, refresh=refresh)


@router.get("/resume-download/{rv_id}")
def download_resume(rv_id: int, db: Session = Depends(get_db)):
    """Download the compiled PDF for a resume version."""
    rv = db.get(ResumeVersion, rv_id)
    if rv is None:
        raise HTTPException(status_code=404, detail="Resume version not found")
    if not rv.pdf_path or not os.path.exists(rv.pdf_path):
        raise HTTPException(status_code=404, detail="No compiled PDF for this resume version")
    return FileResponse(rv.pdf_path, media_type="application/pdf", filename=os.path.basename(rv.pdf_path))


@router.get("/cover-letter/{rv_id}")
def download_cover_letter(rv_id: int, db: Session = Depends(get_db)):
    from backend.resume_tailor.studio import RESUME_DIR
    rv = db.get(ResumeVersion, rv_id)
    if not rv or not rv.pdf_path or "_cv_" not in Path(rv.pdf_path).name:
        raise HTTPException(404, "No cover letter for this version")
    path = RESUME_DIR / Path(rv.pdf_path).name.replace("_cv_", "_letter_")
    if not path.is_file():
        raise HTTPException(404, "No cover letter PDF for this version")
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@router.get("/resume-version/{rv_id}")
def get_resume_version(rv_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Full resume version incl. the LaTeX source (for the dashboard viewer)."""
    rv = db.get(ResumeVersion, rv_id)
    if rv is None:
        raise HTTPException(status_code=404, detail="Resume version not found")
    return {
        "id": rv.id,
        "job_id": rv.job_id,
        "tex_content": rv.tex_content,
        "pdf_path": rv.pdf_path,
        "compiled": bool(rv.pdf_path),
        "generated_at": rv.generated_at.isoformat() if rv.generated_at else None,
    }


@router.post("/{job_id}/resume")
def generate_resume_for_job(
    job_id: int,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Compatibility endpoint for the verified one-page generator."""
    job = crud.get_job(db, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    try:
        packet = packet_for_job(db, job)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"resume_version_id": packet["resume_version_id"], "job_id": job_id,
            "compiled": True, "pdf_path": packet["pdf_path"], "tex_chars": 0}


@router.post("/{job_id}/answers")
def answers_for_job(
    job_id: int,
    payload: AnswersRequest = Body(default=None),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Generate answers to the common questions (or a supplied custom set)."""
    job = crud.get_job(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    payload = payload or AnswersRequest()
    try:
        answers = generate_answers(
            job, questions=payload.questions, max_words=payload.max_words
        )
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=f"Model returned invalid JSON: {exc}") from exc
    return {"job_id": job_id, "answers": answers}


@router.get("/{job_id}/resumes")
def list_job_resumes(job_id: int, db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    return [
        {
            "id": rv.id,
            "pdf_path": rv.pdf_path,
            "compiled": bool(rv.pdf_path),
            "generated_at": rv.generated_at.isoformat(),
            "has_letter": bool(rv.pdf_path and "_cv_" in rv.pdf_path and Path(rv.pdf_path.replace("_cv_", "_letter_")).is_file()),
            "tex_chars": len(rv.tex_content or ""),
        }
        for rv in crud.list_resume_versions(db, job_id=job_id)
    ]


@router.post("/{job_id}/score")
def score_one(job_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    job = crud.get_job(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    try:
        return score_and_store(db, job)
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=f"Model returned invalid JSON: {exc}") from exc


@router.get("/{job_id}")
def get_job(job_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    job = crud.get_job(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    data = job_to_dict(job, include_description=True)
    data["resume_versions"] = [
        {"id": rv.id, "pdf_path": rv.pdf_path, "generated_at": rv.generated_at.isoformat()}
        for rv in crud.list_resume_versions(db, job_id=job_id)
    ]
    return data


@router.post("/{job_id}/status")
def set_status(job_id: int, payload: StatusUpdate, db: Session = Depends(get_db)) -> Dict[str, Any]:
    if payload.status not in JobStatus.ALL:
        raise HTTPException(status_code=400, detail=f"Invalid status. One of {JobStatus.ALL}")
    job = crud.get_job(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status == JobStatus.NEEDS_REVIEW and any(a.status == "pending_review" for a in job.applications):
        raise HTTPException(409, "Resolve the pending attempt in Applications.")
    if job.status == JobStatus.APPLIED or payload.status == JobStatus.APPLIED:
        raise HTTPException(409, "Use the manual application history controls.")
    crud.set_job_status(db, job, payload.status)
    db.commit()
    return job_to_dict(job)
