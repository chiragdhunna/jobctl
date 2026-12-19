"""Local templates and optional LLM-assisted writing. Delivery is separate.

One LLM call per job produces both channel drafts (LinkedIn message + email)
as strict JSON. Quality is enforced in CODE, not just in the prompt:

  * a banned-phrase post-check catches template filler the model was told to
    avoid ("I hope this message finds you well", ...) — any hit flags the
    draft `needs_owner_input` instead of shipping cliché under the owner's name
  * the model self-reports `has_specific_hook`; false -> `needs_owner_input`
  * length guard trims runaway LinkedIn messages (~1000 char InMail ceiling)

Routes through the shared LLM client (Gemini primary, Ollama fallback).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Optional

from backend.llm.client import LLMError, generate
from backend.outreach.prompts import build_outreach_prompt
from backend.outreach.profile_kit import public_facts, ranked, select_facts

logger = logging.getLogger("jobctl.outreach.drafts")

MAX_JD_CHARS = 5000
LINKEDIN_HARD_CAP = 1000  # InMail-style ceiling; prompt aims much shorter

# Post-check ban list (lowercase). Any hit => needs_owner_input.
BANNED_PHRASES = (
    "i hope this message finds you well",
    "i hope this email finds you well",
    "i hope you're doing well",
    "i hope you are doing well",
    "i am writing to express my interest",
    "i'm writing to express my interest",
    "i came across your job posting",
    "i recently came across",
    "dear sir or madam",
    "to whom it may concern",
    "i would be a great fit",
)


def _extract_json(raw: str) -> Dict[str, Any]:
    cleaned = (raw or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start:end + 1])
        raise


def quality_flags(text: str) -> list:
    """Deterministic template-filler detector. Returns list of matched bans."""
    low = (text or "").lower()
    return [p for p in BANNED_PHRASES if p in low]


def _contact_line(contact: Optional[Dict[str, Any]]) -> str:
    if contact and contact.get("name"):
        title = f", {contact['title']}" if contact.get("title") else ""
        return f"{contact['name']}{title}"
    return "the Hiring Team (no individual contact was identified — keep the greeting role-generic)"


def _ai_messages(
    job,
    contact: Optional[Dict[str, Any]] = None,
    applied_at: Optional[str] = None,
    base_resume_data: Optional[Dict[str, Any]] = None,
    notes: str = "",
) -> Dict[str, Any]:
    """Generate both drafts for a job. Returns:

    {"linkedin": {"text", "status"}, "email": {"subject", "text", "status"},
     "has_specific_hook": bool}

    status is "draft" or "needs_owner_input" (template filler detected / thin JD).
    Raises LLMError when the provider is down (caller decides how to surface).
    """
    jd = (job.description_raw or f"{job.title} at {job.company}").strip()
    if len(jd) > MAX_JD_CHARS:
        jd = jd[:MAX_JD_CHARS] + "\n...[truncated]"

    applied_line = ""
    if applied_at:
        applied_line = f"NOTE: the candidate already submitted an application on {applied_at}."

    prompt = build_outreach_prompt(
        job_title=job.title,
        company=job.company,
        job_description=jd,
        candidate_json=json.dumps(base_resume_data, ensure_ascii=False),
        contact_line=_contact_line(contact) + ("\nRecipient context: " + notes if notes else ""),
        applied_line=applied_line,
    )
    raw = generate(prompt, expect_json=True)
    data = _extract_json(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")

    linkedin = str(data.get("linkedin_message") or "").strip()
    subject = str(data.get("email_subject") or "").strip()
    email_body = str(data.get("email_body") or "").strip()
    hook = data.get("has_specific_hook") is True

    if len(linkedin) > LINKEDIN_HARD_CAP:
        linkedin = linkedin[:LINKEDIN_HARD_CAP - 1] + "…"

    def _status(text: str) -> str:
        flags = quality_flags(text)
        if flags:
            logger.warning("Draft for job %s tripped template-filler check: %s", job.id, flags)
            return "needs_owner_input"
        return "draft" if hook else "needs_owner_input"

    if not linkedin or not email_body:
        raise ValueError("Missing channel")

    return {
        "linkedin": {"text": linkedin, "status": _status(linkedin)},
        "email": {"subject": subject or f"{job.title} application — quick note",
                  "text": email_body, "status": _status(email_body)},
        "has_specific_hook": hook,
    }


DEFAULT_TEMPLATE = """Hi {first_name},

{intro} {context}

One example from my work

{proof}

Would you have five minutes this week for a call? I'd like to share how that work relates to the role.

Best,
{name}"""
TOKENS = re.compile(r"\{([^{}]+)\}")
FIELDS = {"first_name", "name", "intro", "company", "role", "proof", "context", "skills", "contact_title"}


def validate_template(template: str) -> None:
    if set(TOKENS.findall(template)) - FIELDS or re.search(r"[{}]", TOKENS.sub("", template)):
        raise ValueError("Use only the listed template fields.")


def draft_messages(
    job,
    contact: Optional[Dict[str, Any]] = None,
    applied_at: Optional[str] = None,
    base_resume_data: Optional[Dict[str, Any]] = None,
    *,
    template: str = "",
    notes: str = "",
    use_ai: bool = False,
) -> dict:
    """The scheduler uses local templates by default, with no network or model call."""
    facts = public_facts() if base_resume_data is None else select_facts(base_resume_data)
    recipient = ((contact or {}).get("name") or "").strip() or "Hiring Team"
    first = recipient.split()[0] if recipient != "Hiring Team" else recipient
    target = f"{job.title} {job.description_raw or ''} {notes}"
    skills, examples, matched = ranked(facts, target)
    intro = (f"I applied for the {job.title} role at {job.company} on {applied_at}."
             if applied_at else f"I'm interested in the {job.title} role at {job.company}.")
    connection = f"Hi {first}, {intro} Would you be open to connecting for a five-minute chat?"
    if len(connection) > 200:
        connection = f"Hi {first[:40]}, I'd appreciate a chance to connect about the opening on your team."
    method = "template"
    if use_ai:
        if template:
            raise ValueError("Choose either a custom template or AI writing.")
        try:
            brief = {
                "name": facts.get("name"), "headline": facts.get("headline"),
                "skills": [s for s in skills[:15] if len(s) <= 60],
                "examples": [s for s in examples[:3] if len(s) <= 900],
                "summary": facts.get("summary") if not examples else "",
            }
            result = _ai_messages(job, contact, applied_at, brief, notes)
            return {**result, "connection": connection, "method": "ai"}
        except (LLMError, TypeError, ValueError):
            logger.info("AI unavailable or incomplete. Using the local outreach template.")
            method = "template_fallback"
    proof = examples[0] if examples else facts.get("summary") or ""
    variables = {
        "first_name": first, "name": facts.get("name", ""), "intro": intro,
        "company": job.company, "role": job.title, "proof": proof, "context": notes,
        "skills": ", ".join(skills[:3]), "contact_title": (contact or {}).get("title") or "",
    }
    missing = set()

    def replace(match):
        key = match[1]
        if not variables[key] and key != "context":
            missing.add(key)
        return variables[key] or ""

    validate_template(template)
    body = TOKENS.sub(replace, template.strip() or DEFAULT_TEMPLATE)
    body = "\n".join(line.rstrip() for line in body.splitlines()).strip()
    if not body or len(body) > 16000:
        raise ValueError("Check template length and fields.")
    ready = matched and not (missing or quality_flags(body))
    status = "draft" if ready else "needs_owner_input"
    return {
        "connection": connection,
        "linkedin": {"text": body, "status": status if len(body) <= LINKEDIN_HARD_CAP else "needs_owner_input"},
        "email": {"subject": f"{job.title} at {job.company} — {facts.get('name') or 'quick introduction'}",
                  "text": body, "status": status},
        "has_specific_hook": matched,
        "method": method,
    }
