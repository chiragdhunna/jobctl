"""Entirely offline career site fixtures."""

import json

import pytest

from backend.scrapers import careers


def markup(item):
    return f'<script type="application/ld+json">{json.dumps(item)}</script>'


def posting(**fields):
    return {
        "@type": "JobPosting", "title": "Python Developer", "datePosted": "2026-08-01",
        "hiringOrganization": {"name": "Example"}, "description": "<p>Build APIs</p>",
        "jobLocation": {"address": {"addressLocality": "Pune", "addressCountry": "IN"}},
        "identifier": {"value": 100}, **fields,
    }


@pytest.fixture
def board(monkeypatch):
    site = "https://careers.example.org"
    seeds = [site + "/careers"]
    pages = {site + "/robots.txt": "User-agent: *\nDisallow: /jobs/blocked"}
    seen = []
    monkeypatch.setattr(careers.config, "load_keywords", lambda: {"career_pages": seeds})

    def read(_self, url, *args, **kwargs):
        seen.append(url)
        return pages.get(url)

    monkeypatch.setattr(careers.CareersScraper, "_read", read)
    return careers.CareersScraper(["Python"], ["India", "Remote"], ["Excluded"]), seeds, site, pages, seen


def test_jobs_from_graph_and_detail_page(board):
    scraper, seeds, site, pages, seen = board
    pages[seeds[0]] = (
        '<script type="application/ld+json">{invalid}</script>'
        '<a href="/jobs/1">Python</a><a href="/jobs/1#apply">Same role</a>'
        '<a href="/jobs/blocked">Blocked</a><a href="//other.example/jobs/2">Outside</a>'
    )
    pages[site + "/jobs/1"] = markup({"@graph": [{"@type": "Organization"}, posting()]}) + '<a href="/jobs/3">x</a>'
    jobs = scraper.scrape()
    assert len(jobs) == 1
    assert seen == [site + "/robots.txt", seeds[0], site + "/jobs/1"]
    job = jobs[0]
    assert job.location == "Pune, India" and job.posted_at == "2026-08-01"
    assert job.external_id == "careers.example.org:100" and job.description_raw.strip() == "Build APIs"


def test_filters_and_remote(board):
    scraper, seeds, site, pages, seen = board
    pages[seeds[0]] = markup([
        posting(title="Dentist"), posting(hiringOrganization={"name": "Excluded"}),
        posting(jobLocation="Germany"), posting(validThrough="2009-01-01"),
        posting(url="http://other.test/jobs/1"),
        posting(url="/vacancies/4", jobLocation=None, jobLocationType="TELECOMMUTE",
                applicantLocationRequirements=[{"name": "India"}], datePosted=None),
    ])
    jobs = scraper.scrape()
    assert len(jobs) == 1 and jobs[0].location == "Remote · India"
    assert jobs[0].posted_at is None and jobs[0].url == site + "/vacancies/4"


def test_crawl_bound_and_cancellation(board):
    scraper, seeds, site, pages, seen = board
    pages[seeds[0]] = "".join(f'<a href="/jobs/{i}">x</a>' for i in range(100))
    scraper.scrape()
    assert len(seen) == scraper.MAX_PER_HOST + 1  # includes robots.txt
    scraper.stopped = lambda: True
    seen.clear()
    assert scraper.scrape() == [] and not seen


def test_invalid_urls_and_nonpublic_dns(monkeypatch):
    for url in ("http://firm.example", "https://localhost", "https://127.0.0.1",
                "https://user:pass@corp.example", "https://example.org:8443/"):
        assert not careers._url(url)
    monkeypatch.setattr(careers.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("10.0.0.1", 443))])
    assert not careers._public("example.org")
