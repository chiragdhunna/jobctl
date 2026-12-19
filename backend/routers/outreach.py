"""Drafting and local review. Only the explicit Gmail endpoint can deliver mail."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import exists, update
from sqlalchemy.orm import Session

from backend.db import crud
from backend.db.models import JobStatus, OutreachContact, OutreachDraft, utcnow
from backend.db.session import get_db
from backend.outreach import gmail
from backend.outreach.contact_finder import LINKEDIN, candidates, find_contact, linkedin_search, page_candidates
from backend.outreach.message_drafter import DEFAULT_TEMPLATE, draft_messages, validate_template
from backend.outreach.profile_kit import BOARDS, profile_kit

router = APIRouter(prefix="/outreach", tags=["outreach"])
EDITABLE = ("draft", "edited", "needs_owner_input")


def _contact_dict(c) -> dict | None:
    if c is None:
        return None
    return {
        "id": c.id, "job_id": c.job_id, "name": c.name, "title": c.title,
        "linkedin_url": c.linkedin_url, "email": c.email,
        "source": c.source, "confidence": c.confidence,
        "found_at": c.found_at.isoformat() if c.found_at else None,
    }


def _draft_dict(d: OutreachDraft) -> dict:
    return {
        "id": d.id, "job_id": d.job_id, "contact_id": d.contact_id,
        "channel": d.channel, "draft_text": d.draft_text, "subject": d.subject,
        "status": d.status,
        "generated_at": d.generated_at.isoformat() if d.generated_at else None,
        "sent_at": d.sent_at.isoformat() if d.sent_at else None,
    }


def _job(db: Session, job_id: int):
    job = crud.get_job(db, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


class DraftOptions(BaseModel):
    notes: str = Field("", max_length=1000)
    template: str = Field("", max_length=4000)
    use_ai: bool = False


def generate_outreach_for_job(db: Session, job, options: DraftOptions | None = None) -> dict:
    """Build drafts before taking the database write lock. Preserve owner-saved contacts."""
    contact = crud.get_outreach_contact(db, job.id)
    contact_data = _contact_dict(contact) or find_contact(job)
    applied_at = None
    if job.status == JobStatus.APPLIED and job.applications:
        latest = max(job.applications, key=lambda a: a.submitted_at or dt.datetime.min)
        if latest.submitted_at:
            applied_at = latest.submitted_at.strftime("%Y-%m-%d")
    options = options or DraftOptions()
    if not options.template and not options.use_ai:
        options.template = crud.get_setting(db, "outreach_template", DEFAULT_TEMPLATE)
    result = draft_messages(job, contact=contact_data, applied_at=applied_at, **options.model_dump())
    if contact is None:
        contact = crud.get_outreach_contact(db, job.id) or crud.upsert_outreach_contact(db, job.id, **contact_data)
    drafts = [
        crud.create_outreach_draft(
            db, job_id=job.id, contact_id=contact.id, channel="linkedin_message",
            draft_text=result["linkedin"]["text"], status=result["linkedin"]["status"],
        ),
        crud.create_outreach_draft(
            db, job_id=job.id, contact_id=contact.id, channel="email",
            draft_text=result["email"]["text"], subject=result["email"]["subject"],
            status=result["email"]["status"],
        ),
        crud.create_outreach_draft(
            db, job_id=job.id, contact_id=contact.id, channel="linkedin_connection",
            draft_text=result["connection"],
        ),
    ]
    db.commit()
    return {"contact": _contact_dict(contact), "drafts": [_draft_dict(d) for d in drafts],
            "method": result["method"]}


@router.get("")
def outreach_overview(db: Session = Depends(get_db)) -> list[dict]:
    return crud.jobs_with_outreach_state(db, [JobStatus.QUEUED, JobStatus.APPLIED, JobStatus.NEEDS_REVIEW])


class ProfileRequest(BaseModel):
    boards: list[Literal["LinkedIn", "Naukri", "Indeed", "Instahyre"]] = Field(min_length=1, max_length=4)
    target: str = Field("", max_length=120)


class TemplateUpdate(BaseModel):
    template: str = Field(max_length=4000)


@router.put("/templates/default")
def save_template(payload: TemplateUpdate, db: Session = Depends(get_db)) -> dict:
    template = payload.template.strip() or DEFAULT_TEMPLATE
    try:
        validate_template(template)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    crud.set_setting(db, "outreach_template", template)
    db.commit()
    return {"template": template}


@router.get("/profiles/boards")
def profile_boards() -> list[str]:
    return list(BOARDS)


@router.post("/profiles/prepare")
def prepare_profiles(payload: ProfileRequest) -> dict:
    try:
        return profile_kit(payload.boards, payload.target)
    except ValueError:
        raise HTTPException(422, "Check the saved candidate profile and add examples first.") from None


def _local_only(request: Request):
    # Only the same-origin local dashboard or loopback CLI may use Gmail.
    local = {"127.0.0.1", "::1", "localhost"}
    if (not request.client or request.client.host not in local or request.url.hostname not in local
            or request.headers.get("origin") not in (None, str(request.base_url).rstrip("/"))):
        raise HTTPException(403, "Use the dashboard with the local backend on localhost.")


@router.get("/gmail/status", dependencies=[Depends(_local_only)])
def gmail_status() -> dict:
    return gmail.status()


@router.get("/{job_id}")
def get_outreach(job_id: int, db: Session = Depends(get_db)) -> dict:
    job = _job(db, job_id)
    contact = crud.get_outreach_contact(db, job_id)
    drafts = crud.list_outreach_drafts(db, job_id)
    return {
        "job_id": job_id, "title": job.title, "company": job.company, "url": job.url,
        "job_status": job.status,
        "contact": _contact_dict(contact) or find_contact(job),
        "leads": candidates(job.description_raw),
        "search": linkedin_search(job.company),
        "template": crud.get_setting(db, "outreach_template", DEFAULT_TEMPLATE),
        "drafts": [_draft_dict(d) for d in drafts],
    }


@router.post("/{job_id}/scan")
def scan_posting(job_id: int, db: Session = Depends(get_db)) -> dict:
    job = _job(db, job_id)
    try:
        return page_candidates(job.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{job_id}/regenerate")
def regenerate(job_id: int, payload: DraftOptions | None = None, db: Session = Depends(get_db)) -> dict:
    try:
        return generate_outreach_for_job(db, _job(db, job_id), payload)
    except ValueError as exc:
        raise HTTPException(422, "Check the template fields and your saved profile.") from exc


class ContactUpdate(BaseModel):
    name: str | None = Field(None, max_length=255)
    title: str | None = Field(None, max_length=255)
    linkedin_url: str | None = Field(None, max_length=512)
    email: str | None = Field(None, max_length=254)


@router.put("/{job_id}/contact")
def set_contact_manually(job_id: int, payload: ContactUpdate, db: Session = Depends(get_db)) -> dict:
    _job(db, job_id)
    fields = {k: (v or "").strip() or None for k, v in payload.model_dump(exclude_unset=True).items()}
    if not fields:
        raise HTTPException(400, "Nothing to update")
    if fields.get("email") and not gmail.EMAIL.fullmatch(fields["email"]):
        raise HTTPException(422, "Enter one plain email address.")
    if fields.get("linkedin_url") and not LINKEDIN.fullmatch(fields["linkedin_url"].split("?")[0]):
        raise HTTPException(422, "Use an HTTPS LinkedIn profile URL.")
    contact = crud.upsert_outreach_contact(
        db, job_id, **fields, source="manual", confidence="high" if payload.name else "none",
    )
    db.commit()
    return _contact_dict(contact)


class DraftUpdate(BaseModel):
    draft_text: str | None = Field(None, max_length=16000)
    subject: str | None = Field(None, max_length=255)


def _get_draft(db: Session, job_id: int, draft_id: int) -> OutreachDraft:
    draft = db.get(OutreachDraft, draft_id)
    if draft is None or draft.job_id != job_id:
        raise HTTPException(404, "Draft not found for this job")
    return draft


def _change(db: Session, draft: OutreachDraft, allowed: tuple, *, check=(), **values) -> dict:
    """Compare and set. A concurrent request must never edit an in-flight message."""
    changed = db.execute(
        update(OutreachDraft).where(
            OutreachDraft.id == draft.id, OutreachDraft.job_id == draft.job_id,
            OutreachDraft.status.in_(allowed), *check,
        ).values(**values).execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "This draft has changed or is locked. Refresh and check its status.")
    db.commit()
    db.refresh(draft)
    return _draft_dict(draft)


@router.put("/{job_id}/draft/{draft_id}")
def save_draft_edits(job_id: int, draft_id: int, payload: DraftUpdate, db: Session = Depends(get_db)) -> dict:
    draft = _get_draft(db, job_id, draft_id)
    fields = payload.model_dump(exclude_none=True)
    if not fields or any(not value.strip() for value in fields.values()):
        raise HTTPException(422, "Include a non-empty message or subject.")
    return _change(db, draft, EDITABLE, status="edited", **fields)


@router.put("/{job_id}/draft/{draft_id}/mark-sent")
def mark_sent(job_id: int, draft_id: int, db: Session = Depends(get_db)) -> dict:
    """Record an external send without calling Gmail."""
    draft = _get_draft(db, job_id, draft_id)
    return _change(db, draft, (*EDITABLE, "gmail_drafted", "delivery_uncertain"),
                   status="sent", sent_at=utcnow())


@router.put("/{job_id}/draft/{draft_id}/skip")
def skip_draft(job_id: int, draft_id: int, db: Session = Depends(get_db)) -> dict:
    return _change(db, _get_draft(db, job_id, draft_id), (*EDITABLE, "delivery_uncertain"), status="skipped")


class GmailAction(BaseModel):
    confirm: Literal["CREATE GMAIL DRAFT", "SEND EMAIL"]
    sender: str = Field(max_length=254)
    recipient: str = Field(max_length=254)
    subject: str = Field(max_length=255)
    body: str = Field(max_length=16000)


@router.post("/{job_id}/draft/{draft_id}/gmail", dependencies=[Depends(_local_only)])
def send_to_gmail(job_id: int, draft_id: int, payload: GmailAction, db: Session = Depends(get_db)) -> dict:
    draft = _get_draft(db, job_id, draft_id)
    contact = crud.get_outreach_contact(db, job_id)
    send = payload.confirm == "SEND EMAIL"
    if send and not gmail.send_enabled():
        raise HTTPException(403, "Direct sending is disabled.")
    if draft.channel != "email" or draft.status not in ("draft", "edited"):
        raise HTTPException(409, "Select a reviewed, unsent email draft.")
    if (not contact or contact.email != payload.recipient or draft.contact_id != contact.id
            or draft.subject != payload.subject or draft.draft_text != payload.body):
        raise HTTPException(409, "The message or recipient changed. Save, refresh and review again.")
    try:
        raw = gmail.encode_message(payload.sender, payload.recipient, payload.subject, payload.body)
        token = gmail.access_token(payload.sender)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except gmail.GmailError as exc:
        raise HTTPException(409, str(exc)) from exc
    previous = draft.status
    reserved = "gmail_sending" if send else "gmail_drafting"
    _change(db, draft, (previous,), status=reserved, check=(
        OutreachDraft.subject == payload.subject,
        OutreachDraft.draft_text == payload.body,
        OutreachDraft.contact_id == contact.id,
        exists().where(OutreachContact.id == contact.id, OutreachContact.email == payload.recipient),
    ))
    try:
        gmail_id = gmail.deliver(token, raw, send=send)
    except gmail.GmailError as exc:
        final = "delivery_uncertain" if isinstance(exc, gmail.UncertainDelivery) else previous
        _change(db, draft, (reserved,), status=final)
        raise HTTPException(502, str(exc)) from exc
    saved = _change(db, draft, (reserved,), status="sent" if send else "gmail_drafted",
                    sent_at=utcnow() if send else None)
    return {**saved, "gmail_id": gmail_id}
