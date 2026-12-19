"""Local, extractive CV selection. A job description supplies weights, never claims."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from uuid import uuid4
from xml.sax.saxutils import escape

from pypdf import PdfReader
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

from backend import config
from backend.db import crud
from backend.profile import load_profile, resume_facts

RESUME_DIR = config.BASE_DIR / "data" / "resumes"
WIDTH, HEIGHT = A4
MARGIN = 38
BODY_WIDTH = WIDTH - MARGIN * 2
_PDF_LOCK = Lock()  # ReportLab's dynamic TrueType subsets share global state.


def _fonts():
    if "StudioRegular" in pdfmetrics.getRegisteredFontNames():
        return
    for regular, bold in (
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("Vera.ttf", "VeraBd.ttf"),  # Bundled with ReportLab
    ):
        if regular != "Vera.ttf" and not (Path(regular).exists() and Path(bold).exists()):
            continue
        pdfmetrics.registerFont(TTFont("StudioRegular", regular))
        pdfmetrics.registerFont(TTFont("StudioBold", bold))
        return


def _tokens(text: str) -> set[str]:
    tokens = set(re.findall(r"[\w]+(?:[./][\w]+)*(?:\+\+|#)?", text.casefold()))
    # Allow both 'CI/CD' and 'Python/Java', while keeping Node.js and C++ intact.
    tokens.update(part for token in list(tokens) if "/" in token for part in token.split("/"))
    return tokens - {
        "a", "an", "and", "as", "at", "be", "by", "for", "from", "in", "is", "it",
        "of", "on", "or", "our", "the", "to", "using", "with", "you", "your", "will",
        "work", "experience", "developer", "engineer", "software", "years", "skills",
    }


def _join(*parts: str, sep: str = "  |  ") -> str:
    return sep.join(p for p in parts if p)


def _rank_projects(facts, score):
    return sorted(
        facts["projects"], key=lambda p: -(
            score(p["name"], p["description"], *p["tech"]) + score(*p["tech"])
        ),
    )


@dataclass
class Line:
    text: str
    paragraph: Paragraph
    gap: float
    height: float
    rule: bool = False


def _line(text, *, size=10.4, bold=False, color="#233246", gap=2.5, rule=False, indent=0) -> Line:
    text = " ".join(text.split())
    style = ParagraphStyle(
        "CV", fontName="StudioBold" if bold else "StudioRegular",
        fontSize=size, leading=size * 1.25, textColor=HexColor(color), leftIndent=indent,
        firstLineIndent=-indent, splitLongWords=True,
    )
    paragraph = Paragraph(escape(text), style)
    _, height = paragraph.wrap(BODY_WIDTH, HEIGHT)
    return Line(text, paragraph, gap, gap + height, rule)


def _render(lines: list[Line], title="Curriculum Vitae") -> bytes:
    buf = io.BytesIO()
    pdf = Canvas(buf, pagesize=A4, invariant=1)
    pdf.setTitle(title)
    pdf.setFillColor(HexColor("#03665D"))
    pdf.rect(MARGIN, HEIGHT - 27, 35, 3, stroke=0, fill=1)
    y = HEIGHT - MARGIN
    for line in lines:
        glyphs = pdfmetrics.getFont(line.paragraph.style.fontName).face.charWidths
        if any(ord(c) not in glyphs for c in line.text):
            raise ValueError("A character is missing from the local PDF font. Check the profile for unsupported symbols.")
        if line.rule:
            pdf.setStrokeColor(HexColor("#B7D1CD"))
            pdf.setLineWidth(0.7)
            pdf.line(MARGIN, y - 7, WIDTH - MARGIN, y - 7)
        y -= line.height
        if y < MARGIN - 0.01:
            raise ValueError("The selected content exceeds one page. Shorten the longest entries.")
        line.paragraph.drawOn(pdf, MARGIN, y)
    pdf.showPage()
    pdf.save()
    buf.seek(0)
    if len(PdfReader(buf).pages) != 1:
        raise ValueError("Could not verify a single-page CV.")
    return buf.getvalue()


def _layout(facts, score, skills):
    header = [_line(facts["name"], bold=True, size=22, color="#122236", gap=0)]
    if facts["headline"]:
        header.append(_line(facts["headline"], bold=True, size=12, color="#03665D"))
    header.append(_line(_join(facts["email"], facts["phone"], facts["location"]), size=10))
    if links := _join(*facts["links"].values()):
        header.append(_line(links, size=9.4, color="#365269"))

    # Measure whole entries and their section headings before choosing any.
    # Higher-priority groups reserve space for a mix of evidence on long CVs.
    sections = ("Skills", "Experience", "Selected projects", "Education", "Certifications")
    headings = {s: _line(s.upper(), bold=True, color="#03665D", size=10, gap=13, rule=True) for s in sections}
    choices = []
    if skills:
        choices.append((98, "Skills", [_line(", ".join(skills[:16]))]))
    if facts["summary"]:
        choices.append((85, "", [_line(facts["summary"], gap=8)]))
    positions = sorted(facts["experience"], key=lambda e: -score(e["title"], *e["highlights"]))[:4]
    for i, job in enumerate(positions):
        details = _join(job["location"], _join(job["start"], job["end"], sep=" - "))
        entry = [_line(_join(job["title"], job["company"]), size=11, bold=True, gap=5)]
        if details:
            entry.append(_line(details, size=9.5, color="#425977", gap=1))
        for text in sorted(job["highlights"], key=lambda h: -score(h))[:3 if i == 0 else 2]:
            entry.append(_line("-  " + text, indent=10))
        choices.append(([100, 88, 63, 42][i], "Experience", entry, job["start"]))
    for i, project in enumerate(_rank_projects(facts, score)[:3]):
        tech = sorted(project["tech"], key=lambda s: -score(s))
        entry = [_line(_join(project["name"], ", ".join(tech[:6])), bold=True, gap=4)]
        if project["description"]:
            entry.append(_line(project["description"]))
        if project["link"]:
            entry.append(_line(project["link"], size=9.2, color="#365269", gap=1))
        choices.append(([96, 78, 48][i], "Selected projects", entry))
    schools = sorted(facts["education"], key=lambda e: -score(e["degree"], e["details"]))
    for i, school in enumerate(schools[:3]):
        details = _join(school["location"], _join(school["start"], school["end"], sep=" - "), school["details"])
        entry = [_line(_join(school["degree"], school["institution"]), bold=True, gap=4)]
        if details:
            entry.append(_line(details, size=9.5, color="#425977", gap=1))
        choices.append((94 if i == 0 else 54, "Education", entry))
    for i, cert in enumerate(sorted(facts["certifications"], key=lambda c: -score(c))[:4]):
        choices.append(([91, 75, 60, 35][i], "Certifications", [_line(cert)]))

    remaining = HEIGHT - MARGIN * 2 - sum(x.height for x in header)
    selected = {"": [], **{s: [] for s in sections}}
    for _, section, entry, *order in sorted(choices, key=lambda item: -item[0]):
        size = sum(x.height for x in entry)
        if section and not selected[section]:
            size += headings[section].height
        if size <= remaining:
            selected[section].append((order, entry))
            remaining -= size
    if not any(selected[s] for s in sections):
        raise ValueError("Shorten the longest profile entries to fit one page.")
    # Relevance determines inclusion, reverse chronology determines reading order.
    selected["Experience"].sort(key=lambda row: row[0], reverse=True)
    lines = list(header)
    for section, entries in selected.items():
        if entries and section:
            lines.append(headings[section])
        lines.extend(line for _, entry in entries for line in entry)
    return _render(lines), "\n".join(line.text for line in lines)


def _letter(facts, title, company, matched, score):
    role = f"the {title} position" if title else "the advertised position"
    opening = f"I'm applying for {role}" + (f" at {company}." if company else ".")
    if matched:
        skills = matched[:4]
        stack = skills[0] if len(skills) == 1 else ", ".join(skills[:-1]) + " and " + skills[-1]
        opening += f" My experience with {stack} aligns with the role."
    evidence = [(score(h), e["company"], h) for e in facts["experience"] for h in e["highlights"]]
    paragraphs = ["Dear Hiring Team,", opening]
    if evidence:
        _, employer, highlight = max(evidence, key=lambda x: x[0])
        # Only change the grammatical subject of obvious action-verb bullets.
        if re.match(r"^(Built|Led|Wrote|[A-Z][a-z]+ed)\s", highlight):
            highlight = "I " + highlight[0].lower() + highlight[1:]
            paragraphs.append(f"At {employer}, {highlight}")
        else:
            paragraphs.append(f"One example of my work at {employer}\n{highlight}")
    projects = [p for p in _rank_projects(facts, score) if p["description"]]
    if projects:
        project = projects[0]
        description = project["description"]
        if re.match(r"^(?:A |An |The )", description):
            paragraphs.append(f"My project {project['name']} is {description[0].lower()}{description[1:]}")
        elif re.match(r"^(?:Real-time|Smart|Automated)\s", description):
            article = "an" if description[0] in "AEIOU" else "a"
            paragraphs.append(f"My project {project['name']} is {article} {description[0].lower()}{description[1:]}")
        else:
            paragraphs.append(f"I'd also like to share my project {project['name']}.\n{description}")
    if not projects and not evidence and facts["summary"]:
        paragraphs.append(facts["summary"])
    paragraphs += [
        "I'd welcome a conversation about the problems your team is working on and how I could contribute. Thank you for considering my application.",
        f"Best regards,\n{facts['name']}\n{facts['email']}",
    ]
    return "\n\n".join(paragraphs)


def _letter_pdf(facts, letter):
    """Offer an attachment if every paragraph fits without clipping or rewriting."""
    lines = [_line(facts["name"], bold=True, size=22, color="#122236", gap=0)]
    lines.append(_line(_join(facts["email"], facts["phone"], facts["location"]), size=10))
    lines.append(_line("COVER LETTER", size=10, gap=18, bold=True, rule=True, color="#03665D"))
    for paragraph in letter.split("\n\n"):
        for index, text in enumerate(paragraph.splitlines()):
            lines.append(_line(text, size=11.5, gap=15 if not index else 3))
    try:
        return _render(lines, "Cover Letter")
    except ValueError:
        # The complete text draft remains available for review.
        return None


def create_packet(description: str, title: str = "", company: str = "", profile: dict | None = None,
                  *, use_ai: bool = False) -> dict:
    """Render verified material. Optional AI may rank existing facts by ID only."""
    profile = profile if profile is not None else load_profile()
    if profile.get("verified") is not True:
        raise ValueError("Review and confirm your facts in CV Studio first.")
    if not (description or "").strip():
        raise ValueError("Provide the job description to tailor the CV.")
    facts = resume_facts(profile)
    title, company = (" ".join((field or "").split())[:250] for field in (title, company))
    words, role = _tokens(description[:100_000]), _tokens(title)

    bonuses, method = {}, "Local selection"
    if use_ai:
        from backend.agents.tailoring_agent import select_evidence
        bonuses, method = select_evidence(facts, title, description)

    def score(*parts):
        tokens = _tokens(" ".join(parts))
        return len(tokens & words) + 2 * len(tokens & role) + max((bonuses.get(p, 0) for p in parts), default=0)

    skills = list(dict.fromkeys(
        [s for group in facts["skills"].values() for s in group]
        + [s for p in facts["projects"] for s in p["tech"]]
    ))
    skills.sort(key=lambda skill: -score(skill))
    matched = [s for s in skills if _tokens(s) and _tokens(s) <= words | role]
    relevant = [s for s in skills if score(s)]
    supporting = [s for p in _rank_projects(facts, score)[:2] if score(*p["tech"]) for s in p["tech"]]
    ranked = list(dict.fromkeys(matched + relevant + supporting))
    if len(ranked) < 5:
        ranked.extend(s for s in skills[:8] if s not in ranked)
    letter = _letter(facts, title, company, matched, score)
    with _PDF_LOCK:
        _fonts()
        pdf, text = _layout(facts, score, ranked)
        letter_pdf = _letter_pdf(facts, letter)
    return {
        "pdf": pdf, "text": text, "matched_skills": matched, "method": method,
        "cover_letter": letter, "cover_letter_pdf": letter_pdf,
    }


def packet_for_job(db, job, profile: dict | None = None, *, use_ai=False) -> dict:
    """Store an immutable PDF in the same history as the existing résumé UI."""
    packet = create_packet(job.description_raw, job.title, job.company, profile, use_ai=use_ai)
    RESUME_DIR.mkdir(parents=True, exist_ok=True)
    path = RESUME_DIR / f"job_{job.id}_cv_{uuid4().hex}.pdf"
    letter_path = path.with_name(path.name.replace("_cv_", "_letter_"))
    try:
        path.write_bytes(packet["pdf"])
        if packet["cover_letter_pdf"]:
            letter_path.write_bytes(packet["cover_letter_pdf"])
        version = crud.create_resume_version(db, job_id=job.id, pdf_path=str(path))
        db.commit()
    except Exception:
        db.rollback()
        path.unlink(missing_ok=True)
        letter_path.unlink(missing_ok=True)
        raise
    return {
        **packet, "pdf_path": str(path), "resume_version_id": version.id,
        "cover_letter_pdf_path": str(letter_path) if packet["cover_letter_pdf"] else None,
    }
