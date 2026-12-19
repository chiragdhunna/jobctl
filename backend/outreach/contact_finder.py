"""Extract literal leads from postings. Never infer an address from a person's name."""

from __future__ import annotations

import html
import re
from urllib.parse import quote_plus, urlsplit

import requests

from backend.outreach.gmail import EMAIL

LINKEDIN = re.compile(r"https://(?:www\.|[a-z]{2}\.)?linkedin\.com/in/[\w%-]+/?", re.I)
_PERSON = re.compile(
    r"(?i:\b(recruiter|hiring manager|talent partner|contact)\s*[:\-]\s*)"
    r"([A-Z][\w'’-]+(?:[ \t]+[A-Z][\w'’-]+){1,3})(?=\s*[,;|(<\n.]|\s*$)"
)
_IGNORE = re.compile(r"no[._-]?reply|privacy|abuse|accessibility|accommodation|support|legal|security|dpo", re.I)
_HIRING = re.compile(r"career|job|recruit|talent|^hr\b|hiring|apply", re.I)
# Only contact known hosted boards. Never follow an untrusted redirect from a JD.
_BOARD_HOSTS = {
    "boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io",
    "jobs.lever.co", "jobs.eu.lever.co", "jobs.ashbyhq.com", "jobs.smartrecruiters.com",
}


def linkedin_search(company: str, role: str = "Recruiter") -> str:
    return "https://www.linkedin.com/search/results/people/?keywords=" + quote_plus(f"{company} {role}")


def candidates(text: str) -> dict:
    """Present separate evidence lists. A link and an address may belong to different people."""
    text = html.unescape((text or "")[:200_000])
    # Bound each regex input even when a board embeds long opaque text.
    emails = dict.fromkeys(
        token for token in (piece.rstrip(".") for piece in re.split(r"[^A-Za-z0-9._+%@-]+", text))
        if 3 <= len(token) <= 254 and EMAIL.fullmatch(token)
        and not _IGNORE.search(token.split("@")[0])
    )
    return {
        "emails": sorted(emails, key=lambda x: not _HIRING.search(x.split("@")[0]))[:10],
        "linkedin": list(dict.fromkeys(m.group() for m in LINKEDIN.finditer(text)))[:10],
        "people": [{"name": match[2], "title": match[1]} for match in _PERSON.finditer(text)][:10],
    }


def page_candidates(url: str) -> dict:
    """Optional bounded lookup of the actual listing, including hrefs removed during scraping."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() not in _BOARD_HOSTS:
        raise ValueError("Only HTTPS links on supported public ATS boards can be scanned.")
    try:
        with requests.get(url, timeout=(3, 5), stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError("The public listing is unavailable. Check the original link.")
            content = bytearray()
            for chunk in response.iter_content(16_384):
                content.extend(chunk)
                if len(content) >= 200_000:
                    break
            return candidates(content.decode("utf-8", errors="ignore"))
    except requests.RequestException:
        raise ValueError("Could not reach the job board.") from None


def find_contact(job) -> dict:
    """Suggest unambiguous leads for review. Never guess among multiple recipients."""
    found = candidates(job.description_raw)
    person = found["people"][0] if len(found["people"]) == 1 else {}
    email = found["emails"][0] if len(found["emails"]) == 1 else None
    linkedin = found["linkedin"][0] if len(found["linkedin"]) == 1 else None
    evidence = bool(person or email or linkedin)
    return {
        "name": person.get("name"), "title": person.get("title"),
        "linkedin_url": linkedin, "email": email,
        "source": "jd_text" if evidence else "not_found",
        "confidence": "medium" if evidence else "none",
    }
