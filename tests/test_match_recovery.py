"""Regression tests for generalist engineering roles and location-aware discovery."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from automation import ats_apply
from backend.db.models import Job, Base, utcnow
from backend.scoring import matching
from backend.scrapers import ats_boards_scraper as ats
from backend.scrapers.web_common import location_ok


@pytest.fixture
def matcher(monkeypatch):
    profile = {
        "country": "India", "work_authorization": "UK sponsorship needed",
        "headline": "Software Engineer",
        "experience": [{"title": "Software Development Engineer", "start": "2022-01",
                        "end": "2024-06", "highlights": ["Python and Java backend development with REST APIs."]}],
        "skills": {"languages": ["Python", "Java", "Ruby", "SQL", "JavaScript", "Dart"],
                   "tools": ["React", "Azure", "AWS", "Docker", "Spring Boot", "FastAPI", "REST APIs",
                             "Gemini", "RAG", "LLM", "GenAI", "Flutter", "Firebase", "PostgreSQL"]},
    }
    monkeypatch.setattr(matching, "load_profile", lambda: profile)
    monkeypatch.setattr(matching.config, "load_keywords", lambda: {
        "locations": ["India", "Remote", "United Kingdom"], "use_resume_roles": True,
    })
    return matching.Matcher()


def job(title="Software Engineer", location="Hyderabad", desc="Build backend services with Python or Ruby."):
    return Job(title=title, location=location, description_raw=desc, company="Company",
               url="https://jobs.lever.co/example/abc", source="lever", status="scored")


@pytest.mark.parametrize("title", ["Software Engineer II", "SDE-1", "SWE2", "Software Development Engineer",
                                    "Full-Stack Developer", "Software Developer"])
def test_generalist_titles_and_two_real_skills(matcher, title):
    r = matcher.evaluate(job(title))
    assert r["eligible"] and r["score"] >= 70
    assert r["matched_skills"] == ["Python", "Ruby"]


@pytest.mark.parametrize("title,location,desc", [
    ("Software Engineer", "India", "Strong hands-on programming skills in Golang. Python Java"),
    ("Software Engineer", "India", "Python Java. Hands-on with Snowflake (minimum 2 years). Training preferred."),
    ("Software Engineer", "India", "Python Java. Minimum 3 years of software development experience."),
    ("Software Engineer", "India", "Python and backend work"),
    ("Software Engineer", "Remote - United States", "Python and Ruby"),
    ("Software Engineer", "London", "Python and Ruby. Unable to offer sponsorship."),
    ("AI Sales Engineer", "India", "Python and Ruby"),
    ("Senior Software Engineer", "India", "Python and Ruby"),
    ("Software Engineer Intern", "India", "Python and Ruby"),
])
def test_mismatches_stay_out(matcher, title, location, desc):
    assert not matcher.evaluate(job(title, location, desc))["eligible"]


def test_required_and_preferred_experience_are_distinct(matcher):
    desc = ("For over 20 years we've delivered software.\n"
            "2–4 years of experience. Proficient in Python, Go or Java.\n"
            "Preferred qualifications\n5+ years of development experience.")
    assert matcher.evaluate(job(desc=desc))["eligible"]
    assert matching.minimum_experience("Software Engineer", desc) == 2
    assert location_ok("Indore", matcher.locations)
    assert not location_ok("Remote, Canada", matcher.locations)


def test_freshness_and_breakdown(matcher):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        start = utcnow()
        a, b, c = job(), job("Senior Software Engineer", "Boston"), job()
        c.last_seen_at = utcnow()
        db.add_all([a, b, c])
        db.commit()
        summary = matching.rank_jobs(db, refresh=True, seen_since=start)
        assert summary["queued"] == 1 and c.status == "queued" and a.status == "scored"
        assert summary["exclusions"] == {"Location": 1, "Seniority": 1, "Stale posting": 1}
    engine.dispose()


def test_workday_country_filtered_page_and_additional_location(monkeypatch, matcher):
    entry = {"name": "Board", "site_url": "https://sample.wd1.myworkdayjobs.com/en-US/test",
             "cxs_url": "https://sample.wd1.myworkdayjobs.com/wday/cxs/sample/test/jobs"}
    def response(data):
        return Mock(json=lambda: data)
    post = Mock(side_effect=[
        response({"total": 21, "jobPostings": [], "facets": [
            {"facetParameter": "locationMainGroup", "values": [
                {"facetParameter": "locationCountry", "values": [{"descriptor": "India", "id": "geo"}]}]}]}),
        response({"jobPostings": [{"title": "SDE II", "locationsText": "2 Locations",
                                  "externalPath": "/job/Paris/Developer_1"}]})
    ])
    monkeypatch.setattr(ats.requests, "post", post)
    monkeypatch.setattr(ats.requests, "get", lambda *a, **kw: response({"jobPostingInfo": {
        "location": "Paris", "additionalLocations": ["Pune, India"], "jobDescription": "Java Python"}}))
    hits = ats.WorkdayScraper([entry], ["Software Engineer"]).scrape()
    assert len(hits) == 1 and "Pune" in hits[0].location
    assert post.call_args.kwargs["json"]["appliedFacets"] == {"locationCountry": ["geo"]}


def test_application_link_normalization():
    for src, url, expected in [
        ("ashby","https://jobs.ashbyhq.com/sample/abc","https://jobs.ashbyhq.com/sample/abc/application"),
        ("greenhouse","https://boards.eu.greenhouse.io/sample/jobs/1","https://job-boards.eu.greenhouse.io/sample/jobs/1"),
    ]:
        assert ats_apply.portal_url(SimpleNamespace(source=src,url=url)) == expected
