"""Bounded discovery on explicitly configured company sites. No browser or API key."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import logging
import re
import socket
import time
from collections import Counter, deque
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests

from backend import config
from backend.scrapers.base import ScrapedJob, posting_time, strip_html
from backend.scrapers.web_common import WebScraper

logger = logging.getLogger("jobctl.scrapers.careers")
JOB_LINK = re.compile(r"/(?:jobs?|careers?|positions?|vacancies|openings?|roles?)(?:[/?_-]|$)", re.I)
AGENT = "jobctl"


def _url(value, base="") -> str:
    """Only canonical HTTPS hosts. Discovered links must stay on the exact configured host."""
    if not isinstance(value, str) or not value or len(value) > 2048 or "\\" in value:
        return ""
    try:
        parts = urlsplit(urljoin(base, value))
        host = parts.hostname or ""
        if (parts.scheme != "https" or parts.netloc.lower() != host
                or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,63}", host)
                or (base and urlsplit(base).hostname != host)):
            return ""
        return parts._replace(netloc=host, fragment="").geturl()
    except ValueError:
        return ""


def _public(host: str) -> bool:
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return bool(addresses) and all(ipaddress.ip_address(result[4][0]).is_global for result in addresses)
    except (OSError, ValueError, UnicodeError):
        return False


def _list(value):
    return value if isinstance(value, list) else [value]


def _text(value):
    if isinstance(value, dict):
        value = value.get("name")
    return value.strip() if isinstance(value, str) else ""


def _location(item):
    labels = []
    if _text(item.get("jobLocationType")).upper() == "TELECOMMUTE":
        labels.append("Remote")
    for place in _list(item.get("jobLocation")):
        address = place.get("address", place) if isinstance(place, dict) else place
        if isinstance(address, dict):
            parts = [_text(address.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry")]
            labels.append(", ".join(filter(None, ("India" if x == "IN" else x for x in parts))))
        else:
            labels.append(_text(address))
    labels.extend(_text(region) for region in _list(item.get("applicantLocationRequirements")))
    return " · ".join(dict.fromkeys(filter(None, labels))) or None


class _Page(HTMLParser):
    """Read JSON-LD graphs and one level of detail links. Never execute page scripts."""

    def __init__(self):
        super().__init__()
        self.in_ld = False
        self.links = []
        self.jobs = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.in_ld = (attrs.get("type") or "").lower().partition(";")[0].strip() == "application/ld+json"
        if tag == "a" and JOB_LINK.search(attrs.get("href") or "") and len(self.links) < 500:
            self.links.append(attrs["href"])

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_ld = False

    def handle_data(self, data):
        if not self.in_ld:
            return
        try:
            nodes = deque(_list(json.loads(data)))
        except (ValueError, RecursionError):
            return
        while nodes and len(self.jobs) < 500:
            node = nodes.popleft()
            if not isinstance(node, dict):
                continue
            types = [_text(t).rsplit("/", 1)[-1] for t in _list(node.get("@type"))]
            if "JobPosting" in types:
                self.jobs.append(node)
            elif "ListItem" in types and node.get("url"):
                self.links.append(node["url"])
            for key in ("@graph", "itemListElement", "item", "mainEntity"):
                if key in node:
                    nodes.extend(_list(node[key]))


class CareersScraper(WebScraper):
    source = "careers"
    MAX_PER_HOST = 8
    MAX_TOTAL = 32
    MAX_BYTES = 2_000_000

    def _read(self, url, deadline, *, robots=False):
        host = urlsplit(url).hostname
        if self.stopped() or time.monotonic() >= deadline or not _public(host):
            return None
        try:
            # Disable ambient .netrc credentials and keep sessions isolated.
            with requests.Session() as session:
                session.trust_env = False
                with session.get(url, timeout=(3, 5), allow_redirects=False, stream=True,
                                 headers={"User-Agent": "jobctl/1.0 (personal job search)"}) as response:
                    if robots and response.status_code in (404, 410):
                        return ""
                    if response.status_code != 200:
                        logger.info("[careers] %s returned HTTP %d", host, response.status_code)
                        return None
                    body = bytearray()
                    for chunk in response.iter_content(32_768):
                        body.extend(chunk)
                        if self.stopped() or len(body) > self.MAX_BYTES or time.monotonic() >= deadline:
                            return None
                    return body.decode("utf-8", errors="replace")
        except requests.RequestException as exc:
            logger.info("[careers] %s failed (%s)", host, type(exc).__name__)
            return None

    def _job(self, item, page_url):
        title = _text(item.get("title"))
        company = _text(item.get("hiringOrganization"))
        location = _location(item)
        url = _url(item.get("url") or page_url, page_url)
        if not company or not url or not self._keep(title, company, location):
            return None
        expiry_text = _text(item.get("validThrough"))
        expiry = posting_time(expiry_text)
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        if expiry and (expiry.date() < now.date() if len(expiry_text) == 10 else expiry < now):
            return None
        identifier = item.get("identifier")
        if isinstance(identifier, dict):
            identifier = identifier.get("value")
        external = f"{urlsplit(url).hostname}:{identifier}" if isinstance(identifier, (str, int)) and identifier else None
        return ScrapedJob(
            source=self.source, external_id=external, title=title, company=company, url=url,
            posted_at=_text(item.get("datePosted")) or None, location=location,
            description_raw=strip_html(_text(item.get("description"))[:60_000]),
        )

    def scrape(self) -> list[ScrapedJob]:
        seeds = config.load_keywords().get("career_pages") or []
        if not isinstance(seeds, list):
            return []
        queue = deque((url, True) for seed in seeds[:self.MAX_TOTAL] if (url := _url(seed)))
        rules, found, counts, visited = {}, {}, Counter(), set()
        deadline = time.monotonic() + 30
        while queue and len(visited) < self.MAX_TOTAL and not self.stopped() and time.monotonic() < deadline:
            url, seed = queue.popleft()
            host = urlsplit(url).hostname
            if url in visited or counts[host] >= self.MAX_PER_HOST:
                continue
            visited.add(url)
            counts[host] += 1
            if host not in rules:
                robot = RobotFileParser()
                text = self._read(f"https://{host}/robots.txt", deadline, robots=True)
                if text is not None:
                    robot.parse(text.splitlines())
                rules[host] = robot
            if not rules[host].can_fetch(AGENT, url):
                continue
            html = self._read(url, deadline)
            if not html:
                continue
            page = _Page()
            try:
                page.feed(html)
                page.close()
            except (ValueError, AssertionError):
                continue
            for item in page.jobs:
                if job := self._job(item, url):
                    found.setdefault(job.url, job)
            if seed:
                for link in page.links:
                    if child := _url(link, url):
                        queue.append((child, False))
        return list(found.values())
