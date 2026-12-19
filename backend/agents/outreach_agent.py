"""Shared draft agent. Delivery requires separate, explicit review."""
from backend.db import crud
from backend.routers.outreach import generate_outreach_for_job


def draft_outreach_message(db, job_id):
    job = crud.get_job(db, job_id)
    if job is None:
        return None
    drafts = crud.list_outreach_drafts(db, job_id)
    if not drafts:
        generate_outreach_for_job(db, job)
        drafts = crud.list_outreach_drafts(db, job_id)
    return next((draft for draft in drafts if draft.channel == "linkedin_message"), None)
