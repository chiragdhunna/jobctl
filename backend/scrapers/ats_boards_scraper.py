"""ATS public-API scrapers (lowest detection risk).

Public JSON endpoints used:
  Greenhouse : https://boards-api.greenhouse.io/v1/boards/{company}/jobs?content=true
  Lever      : https://api.lever.co/v0/postings/{company}?mode=json
  Ashby      : https://api.ashbyhq.com/posting-api/job-board/{company}?includeCompensation=true
  Workday    : POST {tenant CxS}/jobs  (tenant-specific; best-effort, opt-in)

Company lists come from config/keywords.yaml -> `ats_companies`. Only titles
matching the configured target_roles are kept.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Sequence

import requests
from sqlalchemy.orm import Session

from backend import config
from backend.db.models import JobSource
from backend.scrapers.base import (
    BaseScraper,
    ScrapedJob,
    collect_sources,
    strip_html,
    title_matches_roles,
)

logger = logging.getLogger("jobctl.scrapers.ats")

DEFAULT_TIMEOUT = 20
HEADERS = {"User-Agent": "jobctl/0.1 (personal job search; +local)"}


def _slug_to_name(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").strip().title()


class _CompanyListScraper(BaseScraper):
    """Common machinery for the per-company public-board scrapers."""

    def __init__(
        self,
        companies: Sequence[str],
        roles: Sequence[str],
        exclude: Optional[Sequence[str]] = None,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        self.companies = list(companies or [])
        self.roles = list(roles or [])
        self.exclude = {c.lower() for c in (exclude or [])}
        self.timeout = timeout
        self.errors = []

    def _get_json(self, url: str):
        resp = requests.get(url, headers=HEADERS, timeout=self.timeout)
        if resp.status_code != 200:
            self.errors.append(f"HTTP {resp.status_code}")
        if resp.status_code == 404:
            logger.warning("[%s] 404 for %s (bad company slug?)", self.source, url)
            return None
        if resp.status_code != 200:
            logger.warning("[%s] HTTP %s for %s", self.source, resp.status_code, url)
            return None
        try:
            return resp.json()
        except ValueError:
            logger.warning("[%s] non-JSON response from %s", self.source, url)
            return None

    def _scrape_company(self, slug: str) -> List[ScrapedJob]:  # pragma: no cover
        raise NotImplementedError

    def _excluded(self, company: str) -> bool:
        return company.lower() in self.exclude

    def scrape(self) -> List[ScrapedJob]:
        out: List[ScrapedJob] = []
        for slug in self.companies:
            if self.stopped():
                break
            try:
                found = self._scrape_company(slug)
            except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
                self.errors.append(type(exc).__name__)
                logger.warning("[%s] request error for '%s': %s", self.source, slug, exc)
                continue
            logger.info("[%s] %s -> %d matching roles", self.source, slug, len(found))
            out.extend(found)
        return out


class GreenhouseScraper(_CompanyListScraper):
    source = JobSource.GREENHOUSE
    URL = "https://boards-api.greenhouse.io/v1/boards/{company}/jobs?content=true"

    def _scrape_company(self, slug: str) -> List[ScrapedJob]:
        data = self._get_json(self.URL.format(company=slug))
        if not data:
            return []
        out: List[ScrapedJob] = []
        for j in data.get("jobs", []) or []:
            title = j.get("title") or ""
            if not title_matches_roles(title, self.roles):
                continue
            company = j.get("company_name") or _slug_to_name(slug)
            if self._excluded(company):
                continue
            location = (j.get("location") or {}).get("name")
            out.append(
                ScrapedJob(
                    source=self.source,
                    external_id=str(j.get("id")) if j.get("id") is not None else None,
                    title=title,
                    company=company,
                    url=j.get("absolute_url") or "",
                    location=location,
                    description_raw=strip_html(j.get("content")),
                    posted_at=j.get("first_published"),
                )
            )
        return out


class LeverScraper(_CompanyListScraper):
    source = JobSource.LEVER
    URL = "https://api.lever.co/v0/postings/{company}?mode=json"

    def _scrape_company(self, slug: str) -> List[ScrapedJob]:
        data = self._get_json(self.URL.format(company=slug))
        if not data:
            return []
        company = _slug_to_name(slug)
        if self._excluded(company):
            return []
        out: List[ScrapedJob] = []
        for j in data:  # Lever returns a bare list
            title = j.get("text") or ""
            if not title_matches_roles(title, self.roles):
                continue
            cats = j.get("categories") or {}
            places = [cats.get("location"), *(cats.get("allLocations") or [])]
            location = "; ".join(dict.fromkeys(v for v in places if isinstance(v, str) and v))
            description = "\n".join(filter(None, [
                j.get("descriptionPlain") or j.get("descriptionBodyPlain"),
                *(strip_html(section.get("content")) for section in (j.get("lists") or [])),
                j.get("additionalPlain"),
            ]))
            out.append(
                ScrapedJob(
                    source=self.source,
                    external_id=str(j.get("id")) if j.get("id") else None,
                    title=title,
                    company=company,
                    url=j.get("hostedUrl") or j.get("applyUrl") or "",
                    location=location,
                    description_raw=description,
                    posted_at=j.get("createdAt"),
                )
            )
        return out


class AshbyScraper(_CompanyListScraper):
    source = JobSource.ASHBY
    URL = "https://api.ashbyhq.com/posting-api/job-board/{company}?includeCompensation=true"

    def _scrape_company(self, slug: str) -> List[ScrapedJob]:
        data = self._get_json(self.URL.format(company=slug))
        if not data:
            return []
        company = _slug_to_name(slug)
        if self._excluded(company):
            return []
        out: List[ScrapedJob] = []
        for j in data.get("jobs", []) or []:
            if j.get("isListed") is False:
                continue
            title = j.get("title") or ""
            if not title_matches_roles(title, self.roles):
                continue
            places = [j.get("location"), *(v.get("location") for v in j.get("secondaryLocations") or []
                                            if isinstance(v, dict))]
            location = "; ".join(dict.fromkeys(v for v in places if isinstance(v, str) and v))
            if j.get("isRemote") and location and "remote" not in location.lower():
                location = f"{location} (Remote)"
            out.append(
                ScrapedJob(
                    source=self.source,
                    external_id=str(j.get("id")) if j.get("id") else None,
                    title=title,
                    company=company,
                    url=j.get("jobUrl") or j.get("applyUrl") or "",
                    location=location,
                    description_raw=j.get("descriptionPlain"),
                    posted_at=j.get("publishedAt"),
                    salary_range=_ashby_salary(j.get("compensation")),
                )
            )
        return out


class WorkdayScraper(BaseScraper):
    """Best-effort Workday scraper (opt-in).

    Workday has no single public API — each tenant exposes a CxS endpoint. Provide
    entries in keywords.yaml under `ats_companies.workday` as objects, e.g.::

        workday:
          - name: "Some Company"
            cxs_url: "https://company.wd1.myworkdayjobs.com/wday/cxs/company/External/jobs"
            site_url: "https://company.wd1.myworkdayjobs.com/en-US/External"

    If none are configured this scraper is a no-op.
    """

    source = JobSource.WORKDAY
    known = {}

    def __init__(self, entries, roles, exclude=None, timeout: int = DEFAULT_TIMEOUT) -> None:
        self.entries = list(entries or [])
        self.roles = list(roles or [])
        self.exclude = {c.lower() for c in (exclude or [])}
        self.timeout = timeout
        self.errors = []

    def _listings(self, cxs_url, locations):
        from backend.scoring.matching import location_match

        def search(query, facets, offset):
            response = requests.post(cxs_url, headers=HEADERS, timeout=self.timeout, json={
                "appliedFacets": facets, "limit": 20, "offset": offset, "searchText": query,
            })
            response.raise_for_status()
            return response.json() or {}

        # Workday's location IDs are tenant-specific. Prefer country facets and
        # fall back to city facets. Keep the first unfiltered page for remote roles.
        def geography(page):
            for outer in page.get("facets") or []:
                if outer.get("facetParameter") != "locationMainGroup":
                    continue
                for category in sorted(outer.get("values") or [],
                                       key=lambda c: c.get("facetParameter") != "locationCountry"):
                    key = category.get("facetParameter")
                    if key not in ("locations", "locationCountry"):
                        continue
                    ids = [o["id"] for o in category.get("values") or []
                           if o.get("id") and location_match(o.get("descriptor"), locations)]
                    if ids:
                        return {key: ids}
            return {}

        roles = self.roles or [""]
        for idx, query in enumerate(roles[:8]):
            if self.stopped():
                return
            page = search(query, {}, 0)
            yield from page.get("jobPostings") or []
            if idx >= 2 or (page.get("total") or 0) <= 20:
                continue
            facets = geography(page) if locations else {}
            # Concentrate pagination on broad queries. The regular requests
            # still find jobs on boards without filters or matching cities.
            for offset in range(0 if facets else 20, 80, 20):
                if self.stopped():
                    return
                page = search(query, facets, offset)
                rows = page.get("jobPostings") or []
                yield from rows
                if len(rows) < 20 or (page.get("total") and offset + 20 >= page["total"]):
                    break

    def _scrape_entry(self, entry: Dict) -> List[ScrapedJob]:
        from backend.scoring.matching import location_match
        company = entry.get("name") or "Workday"
        cxs_url = entry.get("cxs_url")
        if not cxs_url or company.lower() in self.exclude:
            return []
        site_url = (entry.get("site_url") or "").rstrip("/")
        locations = config.target_locations()
        by_path = {}
        try:
            for jp in self._listings(cxs_url, locations):
                path = jp.get("externalPath") or ""
                title = jp.get("title") or ""
                loc = jp.get("locationsText") or ""
                if (path.startswith("/job/") and title_matches_roles(title, self.roles)
                        and (location_match(loc, locations) or "locations" in loc.lower())):
                    by_path[path] = jp
        except (ValueError, requests.RequestException) as exc:
            self.errors.append(f"{company}: {type(exc).__name__}")

        def priority(path):
            title = by_path[path].get("title") or ""
            senior = re.search(r"\b(?:senior|staff|sr|lead|manager|director|principal|intern|architect)\b", title, re.I)
            return bool(senior), not location_match(by_path[path].get("locationsText"), locations)

        out = []
        fetched = 0
        for path in sorted(by_path, key=priority):
            if self.stopped():
                break
            jp = by_path[path]
            job_id = f"{company}:{path}"
            if cached := self.known.get(job_id):
                description, location, posted = cached.description_raw, cached.location, cached.posted_at
            else:
                if fetched >= 12:
                    continue
                fetched += 1
                try:
                    response = requests.get(cxs_url.rsplit("/", 1)[0] + path, headers=HEADERS, timeout=self.timeout)
                    response.raise_for_status()
                    info = response.json().get("jobPostingInfo") or {}
                except (ValueError, requests.RequestException) as exc:
                    self.errors.append(f"{company} detail: {type(exc).__name__}")
                    continue
                if info.get("canApply") is False:
                    continue
                description = strip_html(info.get("jobDescription"))
                posted = info.get("startDate") or info.get("postedOn") or jp.get("postedOn")
                places = [info.get("location") or jp.get("locationsText"), *(info.get("additionalLocations") or [])]
                location = "; ".join(dict.fromkeys(p for p in places if isinstance(p, str) and p))
            if description and location_match(location, locations):
                out.append(ScrapedJob(
                    source=self.source, external_id=job_id, title=jp["title"], company=company,
                    url=site_url + path, location=location, description_raw=description, posted_at=posted,
                ))
        return out

    def scrape(self) -> List[ScrapedJob]:
        out: List[ScrapedJob] = []
        # One sequential stream per tenant. No SQLite work on these threads.
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="workday") as pool:
            tasks = [(e, pool.submit(self._scrape_entry, e)) for e in self.entries if isinstance(e, dict)]
            for entry, task in tasks:
                try:
                    out.extend(task.result())
                except (ValueError, TypeError, AttributeError, requests.RequestException) as exc:
                    self.errors.append(f"{entry.get('name')}: {type(exc).__name__}")
        return out


class SmartRecruitersScraper(_CompanyListScraper):
    """SmartRecruiters public postings API.

    List:   https://api.smartrecruiters.com/v1/companies/{company}/postings
    Detail: each posting's `ref` URL -> applyUrl + jobAd.sections.jobDescription

    To bound detail calls we filter on title FIRST, then fetch detail only for
    the matches (for description + a real apply URL).
    """

    source = "smartrecruiters"
    LIST_URL = "https://api.smartrecruiters.com/v1/companies/{company}/postings"

    def _location_str(self, loc: Optional[Dict]) -> Optional[str]:
        if not isinstance(loc, dict):
            return None
        if loc.get("fullLocation"):
            return loc["fullLocation"]
        parts = [loc.get("city"), loc.get("region"), loc.get("country")]
        s = ", ".join(p for p in parts if p)
        if loc.get("remote"):
            s = f"{s} (Remote)" if s else "Remote"
        return s or None

    def _scrape_company(self, slug: str) -> List[ScrapedJob]:
        from backend.scoring.matching import location_match
        locations = config.target_locations()
        countries = [code for name,code in (("india","in"),("united kingdom","gb"))
                     if name in {v.casefold() for v in locations}]
        pages = []
        for code in countries or [""]:
            if self.stopped():
                break
            query = "?limit=100" + (f"&country={code}" if code else "")
            if result := self._get_json(self.LIST_URL.format(company=slug) + query):
                pages.extend(result.get("content") or [])
        company_display = _slug_to_name(slug)
        out: List[ScrapedJob] = []
        seen = set()
        for p in pages:
            title = p.get("name") or ""
            if not title_matches_roles(title, self.roles) or p.get("id") in seen:
                continue
            seen.add(p.get("id"))
            company = (p.get("company") or {}).get("name") or company_display
            if self._excluded(company):
                continue
            location = self._location_str(p.get("location"))
            if not location_match(location, locations):
                continue
            if len(out) >= 12:
                break
            url = ""
            description = None
            ref = p.get("ref")
            if self.stopped():
                break
            if ref and ref.startswith("https://api.smartrecruiters.com/"):
                detail = self._get_json(ref)
                if detail:
                    url = detail.get("applyUrl") or detail.get("postingUrl") or ""
                    sections = (detail.get("jobAd") or {}).get("sections") or {}
                    description = "\n".join((sections.get(key) or {}).get("text") or ""
                                            for key in ("jobDescription", "qualifications", "additionalInformation"))
            if not url:
                continue
            out.append(ScrapedJob(
                source=self.source,
                external_id=str(p.get("id")) if p.get("id") else None,
                title=title, company=company, url=url, location=location,
                description_raw=strip_html(description),
                posted_at=p.get("releasedDate"),
            ))
        return out


class RecruiteeScraper(_CompanyListScraper):
    """Recruitee public offers API: https://{company}.recruitee.com/api/offers/

    Descriptions are included in the list response — no per-posting detail call.
    """

    source = "recruitee"
    URL = "https://{company}.recruitee.com/api/offers/"

    def _scrape_company(self, slug: str) -> List[ScrapedJob]:
        data = self._get_json(self.URL.format(company=slug))
        if not data:
            return []
        company_display = _slug_to_name(slug)
        out: List[ScrapedJob] = []
        for o in data.get("offers", []) or []:
            title = o.get("title") or ""
            if not title_matches_roles(title, self.roles):
                continue
            company = o.get("company_name") or company_display
            if self._excluded(company):
                continue
            location = o.get("location") or ", ".join(
                p for p in (o.get("city"), o.get("country")) if p
            ) or None
            out.append(ScrapedJob(
                source=self.source,
                external_id=str(o.get("id")) if o.get("id") else None,
                title=title, company=company,
                url=o.get("careers_url") or o.get("careers_apply_url") or "",
                location=location,
                description_raw=strip_html(o.get("description")),
                posted_at=o.get("published_at"),
                salary_range=(o.get("salary") or None) if isinstance(o.get("salary"), str) else None,
            ))
        return out


def _ashby_salary(comp) -> Optional[str]:
    """Extract a human-readable salary summary from Ashby's compensation object."""
    if not isinstance(comp, dict):
        return None
    summary = comp.get("compensationTierSummary") or comp.get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    tiers = comp.get("compensationTiers") or []
    if tiers and isinstance(tiers, list):
        title = tiers[0].get("title") if isinstance(tiers[0], dict) else None
        if title:
            return str(title)
    return None


# --------------------------------------------------------------------------- #
# Orchestration                                                                #
# --------------------------------------------------------------------------- #
def build_scrapers(
    roles: Sequence[str],
    companies: Dict[str, list],
    exclude: Sequence[str],
) -> List[BaseScraper]:
    scrapers: List[BaseScraper] = []
    if companies.get("greenhouse"):
        scrapers.append(GreenhouseScraper(companies["greenhouse"], roles, exclude))
    if companies.get("lever"):
        scrapers.append(LeverScraper(companies["lever"], roles, exclude))
    if companies.get("ashby"):
        scrapers.append(AshbyScraper(companies["ashby"], roles, exclude))
    if companies.get("workday"):
        scrapers.append(WorkdayScraper(companies["workday"], roles, exclude))
    if companies.get("smartrecruiters"):
        scrapers.append(SmartRecruitersScraper(companies["smartrecruiters"], roles, exclude))
    if companies.get("recruitee"):
        scrapers.append(RecruiteeScraper(companies["recruitee"], roles, exclude))
    return scrapers


def run_ats_scrape(
    db: Session,
    platform_toggles: Optional[Dict[str, bool]] = None,
    *, stopped=lambda: False, progress=None,
) -> Dict[str, Dict]:
    """Scrape all configured ATS boards and persist results.

    Respects platform toggles when provided. Returns a per-source summary.
    """
    roles = config.target_roles()
    companies = config.ats_companies()
    exclude = config.exclude_companies()
    scrapers = build_scrapers(roles, companies, exclude)
    # Reuse recent Workday detail responses only for current listings.
    from datetime import timedelta
    from sqlalchemy import select
    from backend.db.models import Job, utcnow
    for scraper in scrapers:
        if scraper.source == "workday":
            scraper.known = {r.external_id: r for r in db.execute(
                select(Job.external_id, Job.location, Job.description_raw, Job.posted_at).where(
                    Job.source == "workday", Job.description_raw.is_not(None),
                    Job.discovered_at >= utcnow() - timedelta(hours=24)
                )
            )}
    return collect_sources(db, scrapers, platform_toggles or {}, stopped, progress)
