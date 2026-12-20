"""Abstract scraper interface + shared helpers.

A scraper produces :class:`ScrapedJob` records; :func:`persist_scraped_jobs`
upserts them into the ``jobs`` table (dedup on source+external_id / url).

Role matching (keyword-based): a job title matches if it contains ANY distinctive
keyword drawn from the target roles (case-insensitive, with synonym expansion
like GenAI -> "generative ai" / "llm"). Generic words such as "developer" /
"engineer" / "senior" are ignored so they don't match everything. This favours
recall — the local evidence matcher ranks each result for
true fit before anything is queued for application.
"""

from __future__ import annotations

import datetime as dt
import html
from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
import re
from functools import lru_cache
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from backend.db import crud
from backend.db.models import utcnow

logger = logging.getLogger("jobctl.scrapers")

_TAG_RE = re.compile(r"<[^>]+>")
_MULTINEWLINE_RE = re.compile(r"\n\s*\n\s*\n+")

# Words too generic to define a match on their own.
GENERIC_TOKENS = {
    "full", "stack", "development", "developer", "engineer", "senior", "junior", "staff", "lead", "principal",
    "sr", "jr", "i", "ii", "iii", "iv", "the", "a", "an", "of", "and", "or",
    "specialist", "associate", "mid", "level",
}

# Token -> phrases that should also count as a match for that token.
ROLE_SYNONYMS = {
    "fullstack": ["full stack", "full-stack", "fullstack"],
    "genai": ["genai", "generative ai", "gen ai", "gen-ai", "llm", "large language model"],
    "ml": ["ml", "machine learning"],
    "software": ["software engineer", "software developer", "software development engineer",
                 "software engineering", "software application developer", "sde", "swe"],
    "backend": ["backend", "back-end", "back end"],
    "frontend": ["frontend", "front-end", "front end"],
}


@dataclass
class ScrapedJob:
    source: str
    external_id: Optional[str]
    title: str
    company: str
    url: str
    location: Optional[str] = None
    description_raw: Optional[str] = None
    salary_range: Optional[str] = None
    posted_at: object = None


def posting_time(value, now=None):
    """Normalize publisher timestamps to UTC. Unknown/ambiguous ages stay unknown."""
    now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    if not value:
        return None
    text = str(value).strip().lower()
    if text in ("today", "posted today", "posted just now"):
        return now
    if text in ("yesterday", "posted yesterday"):
        return now - dt.timedelta(days=1)
    try:
        match = re.fullmatch(r"(?:posted )?(\d+) (minute|hour|day|week)s? ago", text)
        if match:
            return now - dt.timedelta(**{match[2] + "s": int(match[1])})
        if text.isdigit():
            number = int(text)
            parsed = dt.datetime.fromtimestamp(number / (1000 if number > 10**11 else 1), dt.timezone.utc)
        else:
            parsed = dt.datetime.fromisoformat(str(value).strip().removesuffix(" UTC").replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(dt.timezone.utc).replace(tzinfo=None)
        return parsed if parsed.year >= 2000 else None
    except (ValueError, OverflowError, OSError):
        return None


def strip_html(raw: Optional[str]) -> Optional[str]:
    """Convert an HTML (possibly entity-escaped) blob to readable plain text."""
    if not raw:
        return raw
    text = html.unescape(raw)          # &lt;div&gt; -> <div>
    text = _TAG_RE.sub(" ", text)       # drop tags
    text = html.unescape(text)          # decode any remaining entities
    text = re.sub(r"[ \t]+", " ", text)
    text = _MULTINEWLINE_RE.sub("\n\n", text)
    return text.strip()


def significant_tokens(role: str) -> List[str]:
    role = re.sub(r"full[ -]stack", "fullstack", role, flags=re.I)
    tokens = re.findall(r"[a-z0-9\+#\.]+", role.lower())
    sig = [t for t in tokens if t not in GENERIC_TOKENS and len(t) > 1]
    return sig or tokens  # if a role is ALL generic words, match on all tokens


def role_keywords(roles: Sequence[str]) -> List[str]:
    """Flatten target roles into the set of distinctive keywords/synonyms to match."""
    phrases: List[str] = []
    seen = set()
    for role in roles:
        role = re.sub(r"\s+intern(?:ship)?$", "", role.strip(), flags=re.I)
        if re.match(r"^(?:data |machine learning )", role, re.I):
            phrases.append(role.casefold())
            continue
        if re.search(r"\bapplications? developer\b", role, re.I):
            phrases.append("application developer")
        for tok in significant_tokens(role):
            if tok in {"application", "applications"}:
                continue
            for phrase in ROLE_SYNONYMS.get(tok, [tok]):
                if phrase not in seen:
                    seen.add(phrase)
                    phrases.append(phrase)
    return phrases


@lru_cache(maxsize=64)
def _role_pattern(roles):
    phrases = role_keywords(roles)
    return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, phrases)) + r")(?!\w)", re.I) if phrases else None


def title_matches_roles(title: str, roles: Sequence[str]) -> bool:
    if not roles:
        return True
    pattern = _role_pattern(tuple(roles))
    t = re.sub(r"\b(sde|swe)(?=\d\b)", r"\1 ", title or "", flags=re.I)
    return bool(pattern and pattern.search(t))


class BaseScraper(ABC):
    """All scrapers implement ``scrape() -> list[ScrapedJob]``."""

    source: str = "base"
    stopped = staticmethod(lambda: False)

    @abstractmethod
    def scrape(self) -> List[ScrapedJob]:  # pragma: no cover - interface
        raise NotImplementedError


def persist_scraped_jobs(db: Session, jobs: Sequence[ScrapedJob]) -> Tuple[int, int]:
    """Upsert scraped jobs. Returns (newly_created, total_seen)."""
    created = 0
    for sj in jobs:
        _, was_created = crud.upsert_job(
            db,
            source=sj.source,
            external_id=sj.external_id,
            title=sj.title,
            company=sj.company,
            location=sj.location,
            url=sj.url,
            description_raw=sj.description_raw,
            salary_range=sj.salary_range,
            posted_at=posting_time(sj.posted_at),
            last_seen_at=utcnow(),
        )
        if was_created:
            created += 1
    db.commit()
    return created, len(jobs)


def collect_sources(db, scrapers, toggles, stopped=lambda: False, progress=None):
    """Concurrent HTTP reads, single-threaded writes on the caller's session."""
    summary = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="jobctl-source") as pool:
        futures = {}
        for scraper in scrapers:
            if not toggles.get(scraper.source, True):
                summary[scraper.source] = {"skipped": "disabled"}
                continue
            scraper.stopped = stopped
            futures[pool.submit(scraper.scrape)] = scraper
        for future in as_completed(futures):
            if stopped():
                for other in futures:
                    other.cancel()
                break
            scraper = futures[future]
            name = scraper.source
            try:
                jobs = future.result()
                if name in ("lever", "greenhouse", "ashby", "workday", "smartrecruiters", "recruitee"):
                    from backend.config import target_locations
                    from backend.scoring.matching import location_match
                    targets = target_locations()
                    jobs = [j for j in jobs if j.url and location_match(j.location, targets)]
                created, seen = persist_scraped_jobs(db, jobs)
                summary[name] = {"found": seen, "new": created}
                if getattr(scraper, "errors", None):
                    summary[name]["warnings"] = scraper.errors[:10]
            except Exception as exc:
                db.rollback()
                logger.warning("%s failed (%s)", name, type(exc).__name__)
                summary[name] = {"error": type(exc).__name__}
            if progress:
                progress(name, summary[name])
    return summary
