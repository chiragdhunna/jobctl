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
from backend.resume_tailor.cv_layout import render_cv
from backend.resume_tailor.evidence import IMPACT, audit, posting_parts
from backend.resume_tailor.master import render_master
from backend.resume_tailor.selection import select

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


def _join(*parts: str, sep: str = "  |  ") -> str:
    return sep.join(p for p in parts if p)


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


_ACTION = re.compile(
    r"(^|(?<=[.!?]) )(Added|Automated|Built|Combined|Created|Cut|Delivered|Deployed|Designed|"
    r"Developed|Implemented|Improved|Integrated|Led|Maintained|Managed|Migrated|Reduced|Replaced|"
    r"Scaled|Shipped|Streamlined|Strengthened|Wrote)(?= )"
)


def _first_person(text):
    """Convert action bullets to sentences while leaving names, numbers and clauses alone."""
    return _ACTION.sub(lambda m: m[1] + "I " + m[2].lower(), text)


def _letter(facts, title, company, matched, score):
    role = f"the {title} position" if title else "the advertised position"
    opening = f"I'm applying for {role}" + (f" at {company}." if company else ".")
    if matched:
        skills = matched[:4]
        stack = skills[0] if len(skills) == 1 else ", ".join(skills[:-1]) + " and " + skills[-1]
        opening += f" My experience with {stack} aligns with the role."
    evidence = [(score(h), e["company"], h) for e in facts["experience"] for h in e["highlights"][:3]]
    paragraphs = ["Dear Hiring Team,", opening]
    if evidence:
        evidence.sort(key=lambda x: -x[0])
        first = evidence[0]
        measured = next((entry for entry in evidence if entry[0] and entry[1] != first[1]
                         and IMPACT.search(entry[2]) and _ACTION.match(entry[2])), None)
        for _, employer, highlight in [first] + ([measured] if measured else []):
            if _ACTION.match(highlight):
                paragraphs.append(f"At {employer}, {_first_person(highlight)}")
            else:
                paragraphs.append(f"One example of my work at {employer}\n{highlight}")
    projects = [p for p in facts["projects"] if p["description"]]
    if projects:
        project = projects[0]
        description = project["description"]
        if _ACTION.match(description):
            paragraphs.append(f"For my project {project['name']}, {_first_person(description)}")
        elif re.match(r"^(?:A |An |The )", description):
            paragraphs.append(f"My project {project['name']} is {description[0].lower()}{description[1:]}")
        elif re.match(r"^(?:Real-time|Smart|Automated)\s", description):
            article = "an" if description[0] in "AEIOU" else "a"
            paragraphs.append(f"My project {project['name']} is {article} {description[0].lower()}{description[1:]}")
        else:
            paragraphs.append(f"I'd also like to share my project {project['name']}.\n{description}")
    if not projects and not evidence and facts["summary"]:
        paragraphs.append(facts["summary"])
    paragraphs += [
        "I'd welcome the opportunity to discuss how I could contribute to your team. Thank you for considering my application.",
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
        raise ValueError("Review and confirm your facts in My CV first.")
    if not (description or "").strip():
        raise ValueError("Provide the job description to tailor the CV.")
    public = resume_facts(profile)
    master = profile.get("master_cv")
    title, company = (" ".join((field or "").split())[:250] for field in (title, company))

    bonuses, method = {}, "Local selection"
    if use_ai:
        from backend.agents.tailoring_agent import select_evidence
        bonuses, method = select_evidence(public, title, description, letter_only=bool(master))

    facts, skills, matched, score = select(
        public, title, description, profile.get("certification_tags", {}), bonuses,
    )
    if not (master or skills or facts["experience"] or facts["education"] or facts["projects"] or facts["certifications"]):
        raise ValueError("No relevant qualifications to show. Add confirmed details in My CV.")
    selection = {
        "positions": [row["title"] for row in facts["experience"]],
        "projects": [p["name"] for p in facts["projects"]],
        "certifications": facts["certifications"],
        "skills": skills,
    }
    letter = _letter(facts, title, company, matched, score)
    if master:
        # The ranked facts above are for the letter only. No model output or
        # generated template content enters the locked PDF.
        pdf, text, changes = render_master(master, public, title, description)
        selection = {"master": True, **changes}
        method = "Skills only · " + method + " for letter"
    with _PDF_LOCK:
        _fonts()
        if not master:
            pdf, text = render_cv(facts, skills)
        letter_pdf = _letter_pdf(facts, letter)
    review = audit(public, public if master else facts, text, posting_parts(description), title)
    if master:
        review["profile_dates"] = True
    return {
        "pdf": pdf, "text": text, "selection": selection, "matched_skills": matched, "method": method,
        "ranked_by_model": bool(bonuses),
        "review": review,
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
