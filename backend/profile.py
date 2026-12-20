"""Owner-confirmed local facts. Only the public subset is eligible for CVs."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from backend import config

PROFILE_PATH = config.BASE_DIR / "data" / "profile.json"
Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=250)]
Fact = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Experience(Record):
    company: Fact
    title: Fact
    location: Short = ""
    start: Short = ""
    end: Short = ""
    highlights: list[Fact] = Field(default_factory=list, max_length=50)


class Education(Record):
    institution: Fact
    degree: Fact
    location: Short = ""
    start: Short = ""
    end: Short = ""
    details: Short = ""


class Project(Record):
    name: Fact
    subtitle: Short = ""
    tech: list[Fact] = Field(default_factory=list, max_length=50)
    description: str = Field("", max_length=2000)
    highlights: list[Fact] = Field(default_factory=list, max_length=30)
    link: Short = ""


class Preferences(Record):
    notice_period: Short = ""
    willing_to_relocate: bool | None = None
    remote_ok: bool | None = None
    expected_salary_lpa: float | None = Field(None, ge=0, allow_inf_nan=False)


def _label(question: str) -> str:
    return " ".join(question.casefold().split()).strip(" *?:")


class Profile(Record):
    verified: bool = Field(False, strict=True)
    # Private reference to a content-addressed local PDF, never included in model prompts.
    master_cv: str = Field("", pattern=r"^(?:[a-f0-9]{64})?$")
    name: Short = ""
    first_name: Short = ""
    last_name: Short = ""
    email: Short = ""
    phone: Short = ""
    location: Short = ""
    city: Short = ""
    country: Short = ""
    postal_code: Short = ""
    headline: Short = ""
    summary: str = Field("", max_length=2000)
    links: dict[Short, Short] = Field(default_factory=dict, max_length=12)
    skills: dict[Short, list[Fact]] = Field(default_factory=dict, max_length=50)
    experience: list[Experience] = Field(default_factory=list, max_length=50)
    education: list[Education] = Field(default_factory=list, max_length=20)
    projects: list[Project] = Field(default_factory=list, max_length=100)
    certifications: list[Fact] = Field(default_factory=list, max_length=100)
    # Optional hints for selection only. Do not publish them as credentials or skills.
    certification_tags: dict[Fact, list[Fact]] = Field(default_factory=dict, max_length=100)
    work_authorization: Short = ""
    preferences: Preferences = Field(default_factory=Preferences)
    answers: dict[Fact, Fact] = Field(default_factory=dict, max_length=250)

    @model_validator(mode="after")
    def check_facts(self):
        if self.verified:
            if not self.name or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.email):
                raise ValueError("Enter a full name and valid email before confirming.")
            if not (any(self.skills.values()) or self.projects or self.experience or self.education):
                raise ValueError("Add skills, experience, education or a project first.")
        if sum(map(len, self.skills.values())) > 500:
            raise ValueError("Keep at most 500 skills.")
        if set(self.certification_tags) - set(self.certifications):
            raise ValueError("Associate each keyword list with a saved certification.")
        labels = [_label(q) for q in self.answers]
        if not all(labels) or len(labels) != len(set(labels)):
            raise ValueError("Use distinct, complete questions.")
        if any(re.search(r"\b(password|otp|passcode|verification code|one.time code)\b", q) for q in labels):
            raise ValueError("Keep passwords and verification codes out of the profile.")
        return self


def _usable_link(url: str) -> bool:
    return bool(re.fullmatch(r"https?://[^\s]+", url, re.I)) and not re.search(
        r"replace[-_]|placeholder|example\.(com|org|net)\b", url, re.I
    )


def load_profile() -> dict:
    """Use a local replacement, never silently revert to example facts on error."""
    if PROFILE_PATH.exists():
        return Profile.model_validate_json(PROFILE_PATH.read_bytes()).model_dump()
    seed = json.loads(config.BASE_RESUME_PATH.read_text(encoding="utf-8")) if config.BASE_RESUME_PATH.exists() else {}
    seed["verified"] = False
    profile = Profile.model_validate(seed).model_dump()
    # Guesses are only form suggestions until the owner explicitly confirms.
    parts = profile["name"].split()
    if len(parts) == 2:
        profile["first_name"], profile["last_name"] = parts
    regions = [v.strip() for v in profile["location"].split(",")]
    if len(regions) > 1:
        profile["city"], profile["country"] = regions[0], regions[-1]
    for project in profile["projects"]:
        if not _usable_link(project["link"]):
            project["link"] = ""
    return profile


def save_profile(profile: Profile) -> None:
    PROFILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=PROFILE_PATH.parent, delete=False)
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write(profile.model_dump_json(indent=2).encode("utf-8"))
        tmp.replace(PROFILE_PATH)
    finally:
        tmp.unlink(missing_ok=True)


def resume_facts(profile: dict | None = None) -> dict:
    """Allowlist public CV fields. Never export screening answers or preferences."""
    record = Profile.model_validate(profile if profile is not None else load_profile())
    facts = record.model_dump(include={
        "name", "email", "phone", "location", "links", "headline", "summary",
        "skills", "experience", "education", "projects", "certifications",
    })
    facts["links"] = {k: v for k, v in facts["links"].items() if _usable_link(v)}
    for project in facts["projects"]:
        if not _usable_link(project["link"]):
            project["link"] = ""
    return facts


_FIELDS = {
    "name": ("name", "full name", "your name", "your full name"),
    "first_name": ("first name", "given name", "firstname", "first_name"),
    "last_name": ("last name", "family name", "surname", "lastname", "last_name"),
    "email": ("email", "email address", "e-mail", "e-mail address", "your email"),
    "phone": ("phone", "phone number", "telephone", "mobile", "mobile number", "cell phone"),
    "location": ("location", "current location", "where are you based"),
    "city": ("city", "current city", "city of residence"),
    "country": ("country", "country of residence", "country/region"),
    "postal_code": ("zip", "zip code", "postcode", "postal code", "zip/postal code"),
    "linkedin": ("linkedin", "linkedin url", "linkedin profile", "linkedin profile url"),
    "github": ("github", "github url", "github profile", "github profile url"),
    "portfolio": ("website", "portfolio", "portfolio url", "personal website"),
    "notice_period": ("notice period", "what is your notice period"),
    "willing_to_relocate": ("willing to relocate", "are you willing to relocate"),
    "expected_salary_lpa": ("expected salary (lpa)", "expected ctc (lpa)"),
}


def known_answer(question: str, profile: dict | None = None) -> str | None:
    """Match complete labels only. Country-specific legal answers require exact Q&A."""
    p = profile if profile is not None else load_profile()
    if p.get("verified") is not True:
        return None
    key = _label(question)
    for q, answer in p.get("answers", {}).items():
        if key == _label(q):
            return answer
    for field, aliases in _FIELDS.items():
        if key in aliases:
            if field in ("linkedin", "github", "portfolio"):
                url = p.get("links", {}).get(field, "")
                return url if _usable_link(url) else None
            value = p.get(field, p.get("preferences", {}).get(field))
            if isinstance(value, bool):
                return "Yes" if value else "No"
            return str(value) if value is not None and value != "" else None
    return None


# Each group is a signal, with alternate spellings separated by |.
_ROLES = {
    "Python Backend Developer": ["python", "fastapi|django|flask", "rest|graphql", "postgresql|mysql", "backend"],
    "GenAI Engineer": ["genai|generative ai", "llm|large language model", "rag|embeddings", "prompt engineering", "ollama|gemini|openai"],
    "Flutter Developer": ["flutter", "dart", "android|ios", "fastlane", "firebase|livekit"],
    "Full Stack Developer": ["full stack|full-stack", "react|angular|vue", "node.js|spring boot|django", "javascript|typescript", "rest|graphql"],
    "Java Developer": ["java", "spring boot|spring", "microservices", "hibernate|maven", "kafka|oauth2"],
    "Frontend Developer": ["frontend|front-end", "react|angular|vue", "javascript|typescript", "css|html", "accessibility"],
    "Cloud Engineer": ["aws|azure|gcp", "terraform", "kubernetes|docker", "ci/cd", "cloud"],
    "Data Engineer": ["etl|elt", "spark|airflow", "sql", "warehouse|snowflake|bigquery", "python"],
    "Data Analyst": ["analytics|data analysis", "excel", "sql", "tableau|power bi", "dashboard"],
    "Machine Learning Engineer": ["machine learning", "pytorch|tensorflow", "numpy|pandas", "python", "mlops"],
    "QA Engineer": ["testing|qa", "selenium|playwright", "pytest|junit", "automation", "regression"],
}


def role_recommendations(profile: dict | None = None) -> list[dict]:
    """Rank role families by profile evidence, weighting work and projects higher."""
    facts = load_profile() if profile is None else profile
    experience = facts.get("experience", [])
    work = " ".join(
        [s for e in experience for s in (e.get("title", ""), *e.get("highlights", []))]
        + [s for p in facts.get("projects", []) for s in (
            p.get("name", ""), p.get("subtitle", ""), p.get("description", ""),
            *p.get("tech", []), *p.get("highlights", []))]
    ).casefold()
    other = " ".join([
        facts.get("summary", ""), facts.get("headline", ""), *facts.get("certifications", []),
        *(s for group in facts.get("skills", {}).values() for s in group),
        *(v for ed in facts.get("education", []) for v in (ed.get("degree", ""), ed.get("details", ""))),
    ]).casefold()
    roles = dict(_ROLES)
    for role in list(config.load_keywords().get("target_roles") or []) + [e.get("title") for e in experience]:
        if role and role.casefold() not in {r.casefold() for r in roles}:
            roles[role] = [role.casefold()]
    ranked = []
    for role, groups in roles.items():
        evidence = []
        weight = 0
        for group in groups:
            pattern = r"(?<!\w)(?:" + "|".join(map(re.escape, group.split("|"))) + r")(?!\w)"
            if match := re.search(pattern, work):
                weight += 2
            elif match := re.search(pattern, other):
                weight += 1
            else:
                continue
            evidence.append(match.group())
        language = {"Python Backend Developer": "python", "Java Developer": "java", "Flutter Developer": "flutter"}.get(role)
        if language and language not in evidence:
            continue
        if len(evidence) >= min(2, len(groups)):
            score = weight * 10 if len(groups) > 1 else weight * 30
            ranked.append({"role": role, "score": score, "evidence": evidence})
    return sorted(ranked, key=lambda r: -r["score"])
