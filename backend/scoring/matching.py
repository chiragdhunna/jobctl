"""Bounded, explainable local ranking. No API calls or embeddings required."""
from __future__ import annotations

import datetime as dt
import re

from sqlalchemy import select

from backend import config
from backend.db.models import Job, JobStatus, utcnow
from backend.db import crud
from backend.profile import load_profile, role_recommendations
from backend.scrapers.base import title_matches_roles


def mentions(term, text):
    return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I))


def location_match(location, targets):
    """A remote job restricted to another country is not worldwide."""
    if not targets:
        return True
    text = (location or "").strip().casefold()
    aliases = {
        "united kingdom": ("uk", "england", "london", "scotland", "wales", "united kingdom"),
        "india": ("india", "pune", "mumbai", "bengaluru", "bangalore", "gurugram", "noida",
                  "delhi", "hyderabad", "chennai", "gurgaon", "ahmedabad", "kolkata"),
    }
    for target in targets:
        key = target.strip().casefold()
        if key == "remote":
            if text in ("remote", "remote only", "worldwide", "global", "anywhere") or re.search(
                r"\b(worldwide|anywhere in the world|globally)\b", text
            ):
                return True
        elif any(mentions(alias, text) for alias in aliases.get(key, (key,))):
            return True
    return False


def experience_years(profile):
    """Count non-overlapping employment months, excluding future dates."""
    months = set()
    today = dt.date.today()
    current = today.year * 12 + today.month
    for job in profile.get("experience", []):
        def month(key):
            value = job.get(key, "")
            if value.lower() in ("present", "current", "now"):
                return current
            date = dt.datetime.strptime(value[:7], "%Y-%m")
            return date.year * 12 + date.month
        try:
            start, end = month("start"), month("end")
        except ValueError:
            continue
        months.update(range(max(start, current - 600), min(end, current) + 1))
    return len(months) / 12


class Matcher:
    def __init__(self, profile=None):
        self.profile = load_profile() if profile is None else profile
        settings = config.load_keywords()
        roles = role_recommendations(self.profile) if settings.get("use_resume_roles", True) else []
        self.roles = [r["role"] for r in roles][:6] or settings.get("target_roles", [])
        self.locations = settings.get("locations", [])
        self.excluded = {s.casefold() for s in settings.get("exclude_companies", [])}
        skills = [s for group in self.profile.get("skills", {}).values() for s in group]
        skills += [s for p in self.profile.get("projects", []) for s in p["tech"]]
        skills += [s for role in roles for s in role["evidence"]]
        self.skills = {s.casefold(): s for s in reversed(skills) if len(s.strip()) > 1}
        self.pattern = re.compile(
            r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(self.skills, key=len, reverse=True))) + r")(?!\w)",
            re.I,
        ) if self.skills else None
        self.years = experience_years(self.profile)

    def evaluate(self, job):
        description = (job.description_raw or "")[:30000]
        text = f"{job.title}\n{description}"
        matched = list(dict.fromkeys(self.skills[m[0].casefold()] for m in self.pattern.finditer(text))) if self.pattern else []
        title = bool(self.roles and title_matches_roles(job.title, self.roles))
        location = location_match(job.location, self.locations)
        issues = []
        if not title:
            issues.append("Outside the target job titles")
        if job.source in ("workday", "greenhouse", "lever", "ashby") and job.discovered_at and (
                job.last_seen_at or job.discovered_at) < utcnow() - dt.timedelta(days=2):
            issues.append("Listing has not been seen on its source in the past two days")
        if not description.strip():
            issues.append("Missing job description")
        if self.profile.get("preferences", {}).get("remote_ok") is False and mentions("remote", job.location or ""):
            issues.append("Remote roles disabled in your profile")
        if not location:
            issues.append("Location missing or outside preferences")
        if job.company.casefold() in self.excluded:
            issues.append("Excluded employer")
        if len(matched) < 2:
            issues.append("Fewer than two matching skills")
        senior = re.search(r"\b(staff|principal|lead|director|manager|mgr|architect|head of|senior|sr)\b", job.title, re.I)
        if senior and self.years < 4:
            issues.append("Seniority exceeds documented experience")
        # Include ranges, apostrophes and phrases like "6+ years of software
        # development experience". Avoid treating a company's age as a requirement.
        years = re.compile(
            r"(?<![\d.])(\d{1,2})(?:\s*(?:[-–—]|to)\s*\d{1,2})?(?:\s*(?:\+|plus))?\s*(?:years?|yrs?)\b",
            re.I,
        )
        for period in years.finditer(text):
            prefix = text[max(0, period.start() - 40):period.start()]
            suffix = text[period.end():period.end() + 80]
            requirement = (
                period.start() < len(job.title)
                or re.search(r"\+|plus", period.group())
                or re.search(r"min(?:imum)?\.?|experience|at least|degree with", prefix, re.I)
                or re.search(r"\bexperience\b|^[’']?\s+(?:of |in |with |building |developing |shipping )", suffix, re.I)
            )
            if requirement and int(period[1]) > self.years:
                issues.append(f"Posting mentions {period[1]} years of experience")
                break
        if "sponsor" in self.profile.get("work_authorization", "").lower() and location_match(job.location, ["United Kingdom"]):
            if not re.search(r"(?:offer|provide|available|eligible for|support)\w* (?:\w+ ){0,3}sponsorship|sponsorship (?:is )?available", description, re.I) or re.search(
                r"\b(?:no|not|cannot|without|unable)\b.{0,60}sponsor", description, re.I
            ):
                issues.append("UK visa sponsorship needs confirmation")
        if re.search(r"\b(new grad|university grad|intern(ship)?|graduate trainee)\b", job.title, re.I):
            issues.append("Confirm graduation window and student eligibility")
        score = (30 if title else 0) + (15 if location else 0) + min(45, len(matched) * 10)
        if any(mentions(s, job.title) for s in matched):
            score += 10
        if issues:
            score = min(59, max(0, score - 15 * len(issues)))
        explanation = f"{len(matched)} matching skills across the title and description. "
        return {"score": score, "matched_skills": matched, "gaps": issues, "method": "local",
                "reasoning": explanation + (". ".join(issues) if issues else "Role and location match."),
                "eligible": not issues}


def rank_jobs(db, limit=None, *, refresh=False, stopped=lambda: False):
    """Use keyset pagination, committing one short transaction per page."""
    threshold = crud.get_setting(db, "score_threshold", config.keywords_defaults()["score_threshold"])
    matcher = Matcher()
    statuses = [JobStatus.NEW]
    if refresh:
        statuses.extend([JobStatus.SCORED, JobStatus.QUEUED])
    summary = {"scored": 0, "queued": 0, "failed": 0, "method": "local"}
    last = 0
    while not stopped():
        count = 128 if limit is None else min(128, limit - summary["scored"])
        if count <= 0:
            break
        jobs = db.scalars(select(Job).where(Job.status.in_(statuses), Job.id > last)
                          .order_by(Job.id).limit(count)).all()
        if not jobs:
            break
        for job in jobs:
            result = matcher.evaluate(job)
            queue = result["eligible"] and result["score"] >= threshold
            crud.set_job_score(db, job, score=result["score"], details=result,
                               status=JobStatus.QUEUED if queue else JobStatus.SCORED)
            summary["scored"] += 1
            summary["queued"] += int(queue)
            last = job.id
        db.commit()
    return summary


def within_window(job, hours, include_undated, now=None):
    now = now or utcnow()
    if job.posted_at is None:
        return include_undated
    return job.posted_at <= now and (not hours or job.posted_at >= now - dt.timedelta(hours=hours))
