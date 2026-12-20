"""Bounded, explainable local ranking. No API calls or embeddings required."""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter

from sqlalchemy import select

from backend import config
from backend.db.models import Job, JobStatus, utcnow
from backend.db import crud
from backend.profile import load_profile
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
                  "delhi", "hyderabad", "chennai", "gurgaon", "ahmedabad", "kolkata", "kochi",
                  "indore", "jaipur", "nagpur", "coimbatore", "chandigarh", "thiruvananthapuram",
                  "bhopal", "mysuru", "mysore", "mohali", "trivandrum", "ind"),
    }
    for target in targets:
        key = target.strip().casefold()
        if key == "remote":
            if text in ("remote", "remote only", "worldwide", "global", "anywhere") or re.search(
                r"\b(worldwide|anywhere in the world|globally)\b", text
            ):
                return True
        elif key == "india" and (text == "in" or re.search(r",\s*in(?:\s*\(remote\))?$", text)):
            return True
        elif key == "united kingdom" and (text == "gb" or text.endswith(", gb")):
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


_YEARS = re.compile(
    r"(?<![\d.])(\d{1,2})(?:\s*(?:[-–—]|to)\s*\d{1,2})?(?:\s*(?:\+|plus))?\s*(?:years?|yrs?)\b",
    re.I,
)
_PREFERENCE = re.compile(r"\b(?:nice[ -]to[ -]have|preferred|bonus|optional|a plus|not required)\b", re.I)


def minimum_experience(title, description):
    """Read lower bounds for requirements, excluding preferences and company age."""
    minimum, preferred = 0, False
    for index, line in enumerate([title, *description.splitlines()]):
        if not line.strip():
            continue
        heading = line.strip(" :*-").lower()
        if heading in ("preferred qualifications", "nice to have", "nice-to-haves", "bonus points", "desirable skills"):
            preferred = True
        elif heading.startswith(("minimum", "required", "basic qualifications", "requirements", "must-have")):
            preferred = False
        for period in _YEARS.finditer(line):
            prefix = line[max(0, period.start()-65):period.start()].rsplit(". ", 1)[-1]
            suffix = line[period.end():period.end()+90].split(". ", 1)[0]
            context = prefix + period[0] + suffix
            if index and (preferred or _PREFERENCE.search(context)) and not re.search(
                    r"\b(?:minimum|must[ -]have|at least|mandatory|is required)\b", context, re.I):
                continue
            if index and re.search(r"\b(?:for (?:over |more than )?|past |last )$|(?:founded|company|we.ve been).{0,30}$", prefix, re.I):
                continue
            if index and re.match(r"\s*(?:ago|old|of (?:history|innovation|growth)|in business)\b", suffix, re.I):
                continue
            if (not index or re.search(r"\+|plus", period[0], re.I)
                    or re.search(r"min(?:imum)?\.?|experience|at least|degree with", prefix, re.I)
                    or re.search(r"\bexperience\b|^[’']?\s+(?:of |in |with |building |developing |shipping )", suffix, re.I)):
                minimum = max(minimum, int(period[1]))
    return minimum


def missing_requirement(title, description, skills):
    """Check explicit stack requirements. Ignore optional skills and alternative technologies."""
    for skill, aliases in {
        "Golang": ("go", "golang"), "TypeScript": ("typescript",),
        "Angular": ("angular", "angularjs"), "Snowflake": ("snowflake",),
        "Rust": ("rust",), "Scala": ("scala",), "Kotlin": ("kotlin",),
        "Swift": ("swift",), "PHP": ("php",), "Salesforce": ("salesforce",),
        "SAP": ("sap",), "Spark": ("spark", "pyspark", "apache spark"),
        "SSIS": ("ssis",), "SSRS": ("ssrs",), "Jenkins": ("jenkins",),
        "PyTorch": ("pytorch",),
        "C++": ("c++",), "Python": ("python",), "Java": ("java",),
    }.items():
        if any(s in skills for s in aliases):
            continue
        pattern = r"(?<!\w)(?:" + "|".join(map(re.escape, aliases)) + r")(?!\w)"
        if not re.search(pattern, title + "\n" + description, re.I):
            continue
        for line in [title, *re.split(r"\n|(?<=\.)\s+(?=[A-Z])", description)]:
            if not re.search(pattern, line, re.I):
                continue
            if _PREFERENCE.search(line) or re.search(r"\b(?:one of|such as|either|or|e\.g|any of)\b|/", line, re.I):
                continue
            if (line == title and len(title) < 95 and "," not in title
                    or re.search(r"(?:strong|proficien\w*|expertise|hands.on|must have|mandatory|minimum|"
                                 r"development experience with|extensive).{0,140}?" + pattern,
                                 line, re.I)
                    or re.search(pattern + r"\s+(?:is )?(?:required|mandatory|developer)\b", line, re.I)):
                return skill
    return None


def gap_group(reason):
    for prefix, label in (
        ("Location", "Location"), ("Outside", "Role"), ("Seniority", "Seniority"),
        ("Posting mentions", "Years of experience"), ("Fewer", "Skills"),
        ("UK visa", "Sponsorship"), ("Confirm graduation", "Student eligibility"),
        ("Listing", "Stale posting"), ("Missing job", "Missing description"),
        ("Required skill", "Required technology"), ("Remote", "Remote eligibility"),
    ):
        if reason.startswith(prefix):
            return label
    return "Other requirements"


class Matcher:
    def __init__(self, profile=None):
        self.profile = load_profile() if profile is None else profile
        settings = config.load_keywords()
        self.roles = config.target_roles(self.profile)
        self.resume_roles = settings.get("use_resume_roles", True)
        self.locations = settings.get("locations", [])
        self.excluded = {s.casefold() for s in settings.get("exclude_companies", [])}
        skills = [s for group in self.profile.get("skills", {}).values() for s in group]
        skills += [s for p in self.profile.get("projects", []) for s in p["tech"]]
        self.skills = {s.casefold(): s for s in reversed(skills) if len(s.strip()) > 1}
        if "rest apis" in self.skills:
            for alias in ("rest", "restful", "restful apis"):
                self.skills[alias] = self.skills["rest apis"]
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
        if self.resume_roles and re.search(r"\b(?:sales|recruiter|marketing|account executive|product management|"
                                           r"solutions consultant|data scientist|business development|evangelist)\b", job.title, re.I):
            title = any(mentions(role, job.title) for role in self.roles if not re.search(r"\b(?:software|ai|cloud) engineer\b", role, re.I))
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
        years = minimum_experience(job.title, description)
        if years > self.years:
            issues.append(f"Posting mentions {years} years of experience")
        if ("sponsor" in self.profile.get("work_authorization", "").lower()
                and location_match(job.location, ["United Kingdom"])
                and not (location_match(job.location, ["India"]) and location_match(self.profile.get("country"), ["India"]))):
            if not re.search(r"(?:offer|provide|available|eligible for|support)\w* (?:\w+ ){0,3}sponsorship|sponsorship (?:is )?available", description, re.I) or re.search(
                r"\b(?:no|not|cannot|without|unable)\b.{0,60}sponsor", description, re.I
            ):
                issues.append("UK visa sponsorship needs confirmation")
        if re.search(r"\b(new grad(?:uate)?|university grad|intern(ship)?|graduate trainee|apprentice)\b", job.title, re.I):
            issues.append("Confirm graduation window and student eligibility")
        if not issues and (missing := missing_requirement(job.title, description, self.skills)):
            issues.append(f"Required skill missing from profile: {missing}")
        if not issues and self.resume_roles and re.search(
                r"extensive years of .{0,50}data science|years writing .{0,25}for machine learning", description, re.I
        ) and not any(role in self.roles for role in ("Machine Learning Engineer", "Data Scientist")):
            issues.append("Confirm specialized machine learning experience")
        score = (30 if title else 0) + (15 if location else 0) + min(45, len(matched) * 10 + (5 if len(matched) >= 2 else 0))
        if any(mentions(s, job.title) for s in matched):
            score += 10
        if issues:
            score = min(59, max(0, score - 15 * len(issues)))
        explanation = f"{len(matched)} matching skills across the title and description. "
        return {"score": score, "matched_skills": matched, "gaps": issues, "method": "local",
                "reasoning": explanation + (". ".join(issues) if issues else "Role and location match."),
                "eligible": not issues}


def rank_jobs(db, limit=None, *, refresh=False, stopped=lambda: False, seen_since=None):
    """Use keyset pagination, committing one short transaction per page."""
    threshold = crud.get_setting(db, "score_threshold", config.keywords_defaults()["score_threshold"])
    matcher = Matcher()
    statuses = [JobStatus.NEW]
    if refresh:
        statuses.extend([JobStatus.SCORED, JobStatus.QUEUED])
    summary = {"scored": 0, "queued": 0, "failed": 0, "method": "local"}
    excluded = Counter()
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
            if (seen_since and job.source in ("greenhouse", "lever", "ashby", "workday")
                    and (not job.last_seen_at or job.last_seen_at < seen_since) and result["eligible"]):
                result["gaps"].append("Listing was not confirmed in this search")
                result["eligible"] = False
                result["reasoning"] = "The employer feed did not return this listing in the last search."
            queue = result["eligible"] and result["score"] >= threshold
            crud.set_job_score(db, job, score=result["score"], details=result,
                               status=JobStatus.QUEUED if queue else JobStatus.SCORED)
            summary["scored"] += 1
            summary["queued"] += int(queue)
            if not queue:
                excluded.update({gap_group(gap) for gap in result["gaps"]} or {"Below score threshold"})
            last = job.id
        db.commit()
    summary["exclusions"] = dict(excluded.most_common())
    return summary


def within_window(job, hours, include_undated, now=None):
    now = now or utcnow()
    if job.posted_at is None:
        return include_undated
    return job.posted_at <= now and (not hours or job.posted_at >= now - dt.timedelta(hours=hours))
