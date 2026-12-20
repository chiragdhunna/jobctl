"""The one-page, single-column CV template. Only receives selected public facts."""
from __future__ import annotations

import calendar
import io
from pathlib import Path
import re
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from pypdf import PdfReader
from reportlab.lib.colors import black, blue, white
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

WIDTH, HEIGHT = letter
MARGIN = 34
COLUMN = WIDTH - 2 * MARGIN
REGULAR, BOLD, ITALIC, BOTH = ("CVSerif", "CVSerifBold", "CVSerifItalic", "CVSerifBoldItalic")


def _fonts():
    if REGULAR in pdfmetrics.getRegisteredFontNames():
        return
    families = [
        ("C:/Windows/Fonts", ("pala.ttf", "palab.ttf", "palai.ttf", "palabi.ttf")),
        ("/usr/share/fonts/truetype/liberation2", tuple(
            f"LiberationSerif-{s}.ttf" for s in ("Regular", "Bold", "Italic", "BoldItalic"))),
        ("", ("Vera.ttf", "VeraBd.ttf", "VeraIt.ttf", "VeraBI.ttf")),
    ]
    for folder, files in families:
        paths = [Path(folder) / f for f in files]
        if folder and not all(path.is_file() for path in paths):
            continue
        for key, path in zip((REGULAR, BOLD, ITALIC, BOTH), paths):
            pdfmetrics.registerFont(TTFont(key, str(path)))
        pdfmetrics.registerFontFamily(REGULAR, normal=REGULAR, bold=BOLD, italic=ITALIC, boldItalic=BOTH)
        return


def _date(value):
    if re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", value):
        return f"{calendar.month_name[int(value[5:])]} {value[:4]}"
    return value


def _dates(entry):
    return " - ".join(_date(entry[k]) for k in ("start", "end") if entry[k])


def _safe(value):
    return escape(" ".join(value.split()))


def _emphasis(text, terms):
    """Emphasize technologies already present in a bullet, never insert a keyword."""
    terms = sorted(set(terms), key=len, reverse=True)
    if not terms:
        return _safe(text)
    pattern = r"(?<!\w)(" + "|".join(map(re.escape, terms)) + r")(?!\w)"
    parts = re.split(pattern, text, maxsplit=3, flags=re.I)
    return "".join(f"<b>{escape(p)}</b>" if i % 2 else escape(p) for i, p in enumerate(parts))


class Page:
    def __init__(self, size, leading, spacing):
        self.buf = io.BytesIO()
        self.canvas = Canvas(self.buf, pagesize=letter, invariant=1)
        self.canvas.setTitle("Curriculum Vitae")
        self.size = size
        self.leading = size * leading
        self.spacing = spacing
        self.y = HEIGHT - 17
        self.lines = []

    def icon(self, kind, x, y):
        """Small vector contact marks. Keep the adjacent text selectable."""
        c = self.canvas
        c.saveState()
        c.translate(x, y)
        c.setLineWidth(.75)
        if kind == "email":
            c.roundRect(0, 0, 10, 7, 1, stroke=0, fill=1)
            c.setStrokeColor(white)
            c.line(.2, 6.6, 5, 3)
            c.line(5, 3, 9.8, 6.6)
        elif kind == "linkedin":
            c.roundRect(0, -1, 9, 9, 1, stroke=0, fill=1)
            c.setFillColor(white)
            c.setFont("Helvetica-Bold", 7)
            c.drawString(1.3, .2, "in")
        elif kind == "phone":
            c.setLineWidth(2)
            c.bezier(1, 7, 1, 4, 5, 0, 8, 0)
            c.setLineWidth(3)
            c.line(1.4, 8, 2.6, 5.4)
            c.line(6.1, 1.6, 8.6, .3)
        elif kind == "github":
            c.setFont("Helvetica-Bold", 8)
            c.drawString(-1, .5, "</>")
        else:
            c.circle(4.8, 3.5, 4.4)
            c.ellipse(3, -.9, 6.6, 7.9)
            c.line(.4, 3.5, 9.2, 3.5)
        c.restoreState()

    def header(self, facts):
        c = self.canvas
        name = " ".join(facts["name"].split())
        font_size = min(28, COLUMN / max(1, pdfmetrics.stringWidth(name.upper(), BOLD, 1)))
        if font_size < 15:
            raise ValueError("Shorten your display name to fit the header.")
        self.y -= font_size * .75
        runs = [(ch.upper(), font_size if i == 0 or name[i-1].isspace() else font_size * .80)
                for i, ch in enumerate(name)]
        width = sum(pdfmetrics.stringWidth(ch, BOLD, size) for ch, size in runs)
        text = c.beginText((WIDTH - width) / 2, self.y)
        for ch, size in runs:
            text.setFont(BOLD, size)
            text.textOut(ch)
        c.drawText(text)
        self.lines.append(name)
        links = facts["links"]
        contacts = []
        if facts["phone"]:
            contacts.append(("phone", facts["phone"], "tel:" + re.sub(r"[^+\d]", "", facts["phone"])))
        if facts["email"]:
            contacts.append(("email", facts["email"], "mailto:" + facts["email"]))
        for key, title in (("linkedin", "LinkedIn"), ("github", "GitHub"), ("portfolio", "Portfolio")):
            if links.get(key):
                contacts.append((key, title, links[key]))
        for size in (10, 9.5, 9, 8.5):
            lengths = [14 + pdfmetrics.stringWidth(label, REGULAR, size) for _, label, _ in contacts]
            width = sum(lengths) + 17 * (len(contacts) - 1)
            if width <= COLUMN:
                break
        if width > COLUMN:
            raise ValueError("Shorten the contact information to keep a single header row.")
        self.y -= 21
        x = (WIDTH - width) / 2
        c.setFont(REGULAR, size)
        for i, ((key, label, url), length) in enumerate(zip(contacts, lengths)):
            if i:
                c.drawCentredString(x - 8.5, self.y, "|")
            self.icon(key, x, self.y + .2)
            c.setFillColor(black if key == "phone" else blue)
            c.drawString(x + 14, self.y, label)
            c.setFillColor(black)
            c.linkURL(url, (x, self.y - 2, x + length, self.y + size), relative=0, thickness=0)
            x += length + 17
        self.lines.append(" | ".join(label for _, label, _ in contacts))
        self.y -= 3

    def section(self, title):
        self.lines.append(title.upper())
        self.y -= self.size * 1.13 + self.spacing
        c = self.canvas
        c.setFont(BOLD, self.size * 1.16)
        c.drawString(MARGIN, self.y, title.upper())
        self.y -= 4.5
        c.setLineWidth(.55)
        c.line(MARGIN, self.y, WIDTH - MARGIN, self.y)

    def row(self, markup, *, right="", url="", bullet=False, gap=0):
        self.y -= gap
        indent = 12 if bullet else 0
        reserve = pdfmetrics.stringWidth(right, REGULAR, self.size) + 10 if right else 0
        if reserve > COLUMN * .55:
            raise ValueError("Shorten the date or project link label.")
        style = ParagraphStyle("entry", fontName=REGULAR, fontSize=self.size, leading=self.leading,
                               splitLongWords=True, spaceBefore=0, spaceAfter=0)
        p = Paragraph(markup, style)
        _, h = p.wrap(COLUMN - indent - reserve, HEIGHT)
        if not h:
            return
        baseline = self.y - self.size
        self.y -= h
        c = self.canvas
        if bullet:
            c.circle(MARGIN + 4, baseline + self.size * .29, 1.45, stroke=0, fill=1)
        p.drawOn(c, MARGIN + indent, self.y)
        if right:
            c.setFont(REGULAR, self.size)
            if url:
                c.setFillColor(blue)
                c.linkURL(url, (WIDTH-MARGIN-reserve, baseline-2, WIDTH-MARGIN, baseline+self.size), thickness=0)
            c.drawRightString(WIDTH - MARGIN, baseline, right)
            c.setFillColor(black)
        self.lines.append(("- " if bullet else "") + p.getPlainText() + ("    " + right if right else ""))

    def finish(self):
        if self.y < 22:
            return None
        content = "\n".join(self.lines)
        glyphs = pdfmetrics.getFont(REGULAR).face.charWidths
        if any(ord(ch) not in glyphs for ch in content if not ch.isspace()):
            raise ValueError("Unsupported character in CV. Check your profile or install a compatible font.")
        self.canvas.showPage()
        self.canvas.save()
        self.buf.seek(0)
        if len(PdfReader(self.buf).pages) != 1:
            raise ValueError("Could not verify a single-page CV.")
        return self.buf.getvalue(), content


def render_cv(facts, skills, *, max_highlights=8):
    """Keep selected roles, projects and credentials intact while adjusting density."""
    _fonts()
    keywords = [s for group in skills.values() for s in group]
    latest_limit = min(max_highlights, 6) if len(facts["experience"]) > 1 else max_highlights
    for size, leading, gap, bullets, examples in (
        (11, 1.29, 14, max_highlights, 3),
        (10.6, 1.24, 11, max_highlights, 3),
        (10.2, 1.19, 9, max_highlights, 3),
        (10, 1.16, 8, 6, 2),
        (9.7, 1.15, 7, 4, 2),
        (9.5, 1.14, 6, 3, 1),
    ):
        page = Page(size, leading, gap)
        page.header(facts)
        if facts["summary"]:
            page.section("Summary")
            page.row(_safe(facts["summary"]))
        if facts["experience"]:
            page.section("Experience")
        for n, job in enumerate(facts["experience"]):
            description = f"<b>{_safe(job['title'])}</b>, <i>{_safe(job['company'])}</i>"
            if job["location"]:
                description += ", " + _safe(job["location"])
            page.row(description, right=_dates(job), gap=5 if n else 0)
            limit = min(bullets, latest_limit) if n == 0 else 3
            for text in job["highlights"][:limit]:
                page.row(_emphasis(text, keywords), bullet=True, gap=2)
        if facts["projects"]:
            page.section("Projects")
        for n, project in enumerate(facts["projects"]):
            title = f"<b><i>{_safe(project['name'])}</i></b>"
            if project["subtitle"]:
                title += f"<b> - {_safe(project['subtitle'])}</b>"
            link = project["link"]
            host = urlsplit(link).hostname
            label = "View on GitHub" if host in ("github.com", "www.github.com") else "View project"
            page.row(title, right=label if link else "", url=link, gap=5 if n else 0)
            points = project["highlights"] or [project["description"] or ", ".join(project["tech"])]
            for text in points[:examples]:
                page.row(_emphasis(text, project["tech"]), bullet=True, gap=2)
        if skills:
            page.section("Skills")
        for key, items in skills.items():
            page.row(f"<b>{_safe(key)}</b> &nbsp; {_safe(', '.join(items))}", gap=.6)
        if facts["certifications"]:
            page.section("Certifications")
            for title in facts["certifications"]:
                page.row(_safe(title), bullet=True, gap=1.5)
        if facts["education"]:
            page.section("Education")
        for school in facts["education"]:
            label = f"<b>{_safe(school['degree'])}</b> - <i>{_safe(school['institution'])}</i>"
            if school["details"]:
                label += " &nbsp;|&nbsp; " + _safe(school["details"])
            page.row(label, right=_dates(school))
        result = page.finish()
        if result:
            return result
    raise ValueError("The selected facts exceed one page. Shorten the summary or longest bullets in My CV.")
