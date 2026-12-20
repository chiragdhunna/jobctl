"""Local, explainable checks on the text actually printed on the CV.

A concept match is a relevance signal only. Never turn a related term from the
posting into an applicant skill (e.g. Docker cannot prove Kubernetes).
"""
from __future__ import annotations

import re

from backend.scoring.matching import experience_years, minimum_experience


def _words(expression):
    return re.compile(r"(?<!\w)(?:" + expression + r")(?!\w)", re.I)


# Terms on the left are review labels, not text to be inserted into a CV.
_TECH = {
    "Java": r"Java", "Python": "Python", "Spring": "Spring(?: Boot)?",
    "Kubernetes": "Kubernetes|K8s", "Docker": "Docker", "Terraform": "Terraform",
    "Redis": "Redis", "React": r"React(?:\.js)?", "TypeScript": "TypeScript",
    "JavaScript": "JavaScript", "C++": r"C\+\+", "C#": "C#", "Go": "Golang",
    "FastAPI": "FastAPI", "Django": "Django", "Node.js": r"Node\.?js",
    "SQL": "SQL", "PostgreSQL": "PostgreSQL|Postgres", "MongoDB": "MongoDB",
    "Linux": "Linux", "Angular": "Angular", "Kotlin": "Kotlin", "Jenkins": "Jenkins",
    "CI/CD": r"CI/CD|continuous integration", "AWS": "AWS|Amazon Web Services",
    "Azure": r"Azure(?!\s+DevOps)", "Azure DevOps": "Azure DevOps",
    "GCP": "GCP|Google Cloud", "CloudWatch": "CloudWatch",
    "Prometheus": "Prometheus", "Grafana": "Grafana", "Elasticsearch": "Elasticsearch",
    "SIP": "SIP", "VoIP": "VoIP|voice over IP", "B2BUA": "B2BUA",
    "OAuth": r"OAuth(?:\s*2(?:\.0)?)?", "Kafka": "(?:Apache )?Kafka", "Flutter": "Flutter",
    "Multithreading": r"multi[- ]?thread(?:ed|ing)", "Asynchronous programming": r"async(?:hronous)?",
    "Profiling": "profiling", "RAG": r"RAG|retrieval[- ]augmented generation",
}
TECH = {term: _words(expr) for term, expr in _TECH.items()}

# Expand *selection* to include concrete implementations of JD concepts.
# Matching evidence must come from the verified profile.
_TOPICS = {
    "Real-time systems": r"real[ -]?time|live stream(?:ing)?|LiveKit|WebSockets?|low[ -]latency|call control|VoIP",
    "Cloud": r"cloud|AWS|Azure|GCP|serverless",
    "Backend": r"back[ -]?end|server[ -]side|microservices?|Spring Boot|FastAPI|REST(?:ful)?|APIs?",
    "Full stack": r"full[ -]?stack|front[ -]?end|React|user interface|UI",
    "Containers": r"containers?|containeri[sz]ation|Docker|Kubernetes|K8s",
    "Monitoring": r"monitoring|observability|telemetry|dashboards?|alerts?|CloudWatch|Grafana|Prometheus|Elasticsearch",
    "Delivery": r"CI/CD|continuous (?:integration|delivery)|deploy(?:ment|ing|ments)?|release cycle|build distribution|Fastlane|DevOps",
    "Security": r"security|authentication|auth|OAuth2?|JWT|authorization",
    "Performance": r"performance|latency|response times?|scal(?:e|ing|able|ability)|availability|reliability|caching|Redis",
    "Automation": r"automat(?:ion|e|ed|ing)|scripting|scripts?|workflow[s]?",
    "AI agents": r"(?:AI|LLM|autonomous|multi-step) agents?|agentic|tool calling",
    "AI": r"AI|GenAI|LLMs?|RAG|embeddings|generative AI",
    "Migration": r"migration|migrate|migrating",
}
TOPICS = {k: _words(v) for k, v in _TOPICS.items()}
CLAIM = re.compile(r"\b(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b", re.I)
IMPACT = re.compile(r"\b\d[\d,.]*\+?\s*(?:%|ms\b|seconds?\b|concurrent\b|users\b|x\b|times\b)", re.I)
_HEADINGS = re.compile(
    r"\b(minimum qualifications|basic qualifications|must[ -]haves?|required (?:skills|qualifications)|"
    r"requirements|(?:preferred|desired) (?:skills|qualifications)|nice[ -]to[ -]haves?|bonus (?:points|round)|"
    r"responsibilities|position expectations|what you.ll do|what you.ll need|what we.re looking for)\b", re.I
)


def posting_parts(description):
    """Handle both copied text and single-line, HTML-stripped ATS descriptions."""
    text = re.sub(r"(?im)^[ \t]*(requirements|responsibilities)[ \t]*$", r"\1:", description[:100000])
    text = " ".join(text.split())
    tail = re.search(r"(?:#LI-\w+|\bjoin us in |\bour benefits\b|\bequal opportunity\b|\bdisclaimer\b|"
                     r"\bwhy [\w.&-]+ ?\?|\bbenefits and perks\b)", text, re.I)
    if tail and tail.start() > 150:
        text = text[:tail.start()]
    # A sentence like "in addition to the Minimum Qualifications" inside
    # preferred qualifications must not switch the remainder to required.
    headings = []
    for match in _HEADINGS.finditer(text):
        before = text[max(0, match.start()-8):match.start()]
        if re.search(r"\b(?:the|our|these|those|your|to|in) $", before, re.I):
            continue
        # Single-word headings are common nouns in "changing requirements"
        # or "additional responsibilities". Look for a heading boundary.
        if (match[1] in ("requirements", "responsibilities") and before
                and text[match.end():match.end()+1] != ":" and not before.endswith(". ")):
            continue
        headings.append(match)
    sections = {"required": [], "preferred": [], "duties": []}
    for index, heading in enumerate(headings):
        end = headings[index+1].start() if index+1 < len(headings) else len(text)
        label = heading[1].lower()
        key = ("preferred" if label.startswith(("preferred", "desired", "nice", "bonus"))
               else "duties" if label.startswith(("responsibilities", "position", "what you", "what we")) and "need" not in label
               else "required")
        sections[key].append(text[heading.end():end])
    if not headings:
        sections["duties"].append(text)
    else:
        # Preserve the role summary and any title embedded by the source.
        sections["duties"].append(text[:headings[0].start()])
    return {k: " ".join(values) for k, values in sections.items()}


def subjects(text, patterns=TOPICS):
    return {key for key, pattern in patterns.items() if pattern.search(text)}


def professional_years(rows):
    return experience_years({"experience": [
        job for job in rows if not re.search(r"\b(?:intern|internship|apprentice|apprenticeship)\b", job["title"], re.I)
    ]})


def claimed_years(summary):
    return max((float(m[1]) for m in CLAIM.finditer(summary)), default=0)


def audit(public, chosen, text, parts, title):
    """Compare printed terms to the source facts, keeping omissions separate from genuine gaps."""
    # Do not count a name or email address as technical evidence.
    content = "\n" + text.split("\n", 2)[-1]
    printed = " ".join(content.split())
    body = re.split(r"\n(?:SKILLS|CERTIFICATIONS|EDUCATION)\n", content, maxsplit=1)[0]
    bullets = [line for line in body.splitlines() if line.lstrip().startswith(("- ", "• "))]
    examples = " ".join(bullets)
    skills = re.split(r"\n(?:CERTIFICATIONS|EDUCATION)\n", content.partition("\nSKILLS\n")[2], maxsplit=1)[0]
    library = " ".join([
        *(s for group in public["skills"].values() for s in group),
        *(h for job in public["experience"] for h in job["highlights"]),
        *(t for p in public["projects"] for t in (p["description"], *p["highlights"], *p["tech"])),
    ])
    results = {"demonstrated": [], "listed": [], "omitted": [], "missing": [], "preferred": [], "other": []}
    for label, pattern in TECH.items():
        required, preferred = parts["required"], parts["preferred"]
        hit = pattern.search(required)
        if not (hit or pattern.search(preferred) or pattern.search(title + " " + parts["duties"])):
            continue
        if pattern.search(examples):
            bucket = "demonstrated"
        elif pattern.search(printed):
            bucket = "listed"
        elif pattern.search(library):
            bucket = "omitted"
        elif hit:
            clause = re.split(r"[•.;]", required[hit.end():], maxsplit=1)[0]
            before = re.split(r"[•.;]", required[:hit.start()])[-1]
            optional = re.search(r"\b(?:desirable|preferred|optional|a plus|not required)\b", before + clause, re.I)
            alternatives = re.search(r"\b(?:or|one of|any of|such as|for example)\b", before + clause, re.I)
            bucket = "preferred" if optional else "other" if alternatives else "missing"
        else:
            bucket = "preferred" if pattern.search(preferred) else "other"
        results[bucket].append(label)
    visible = professional_years(chosen["experience"])
    results["months"] = round(visible * 12)
    results["requested_years"] = minimum_experience(title, parts["required"] or parts["duties"])
    results["summary_adjusted"] = chosen["summary"] != public["summary"]
    results["impact_bullets"] = sum(bool(IMPACT.search(line)) for line in bullets)
    topics = subjects(title + " " + " ".join(parts.values()))
    results["examples"] = sorted(subjects(examples) & topics)
    results["listed_topics"] = sorted((subjects(printed) & topics) - set(results["examples"]))
    results["uncovered_topics"] = sorted(topics - subjects(printed))
    results["skills_only"] = [
        key for key, pattern in TECH.items() if key not in results["listed"]
        and pattern.search(skills) and not pattern.search(examples) and subjects(key) & topics
    ]
    return results
