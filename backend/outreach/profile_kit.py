"""Build board-specific profile copy from selected, public résumé facts only."""

from __future__ import annotations

import re

BOARDS = {
    "LinkedIn": ("https://www.linkedin.com/in/me/", "Headline", "About"),
    "Naukri": ("https://www.naukri.com/mnjuser/profile", "Resume headline", "Profile summary"),
    "Indeed": ("https://profile.indeed.com/", "Headline", "Professional summary"),
    "Instahyre": ("https://www.instahyre.com/candidate/", "Professional title", "Summary"),
}


def public_facts() -> dict:
    from backend.profile import resume_facts

    return select_facts(resume_facts())


def select_facts(raw: dict) -> dict:
    """Exclude phone, email, address, links, preferences and application answers."""
    return {
        "name": raw.get("name", ""),
        "headline": raw.get("headline", ""),
        "summary": raw.get("summary", ""),
        "skills": raw.get("skills", {}),
        "experience": [
            {key: entry.get(key) for key in ("title", "company", "highlights")}
            for entry in raw.get("experience", [])
        ],
        "projects": [
            {key: entry.get(key) for key in ("name", "description", "tech")}
            for entry in raw.get("projects", [])
        ],
        "certifications": raw.get("certifications", []),
    }


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9][a-z0-9+#.-]*", text.lower().replace(". ", " "))) - {
        "we", "and", "the", "for", "are", "our", "a", "an", "of", "to", "in", "on", "with",
    }


def ranked(facts: dict, target: str) -> tuple[list[str], list[str], bool]:
    """Keep whole source statements. Prefer experience and projects that overlap the target."""
    wanted = _terms(target)
    groups = facts.get("skills") or {}
    skills = [s for group in groups.values() for s in group] if isinstance(groups, dict) else groups
    examples = [
        highlight for role in facts.get("experience", []) for highlight in role.get("highlights") or []
    ]
    examples.extend(
        f"{project['name']} — {project['description']}"
        for project in facts.get("projects", []) if project.get("name") and project.get("description")
    )

    def rank(items):
        return sorted(dict.fromkeys(item.strip() for item in items if isinstance(item, str) and item.strip()),
                      key=lambda item: len(_terms(item) & wanted), reverse=True)

    skills, examples = rank(skills), rank(examples)
    matched = bool(examples and _terms(examples[0]) & wanted)
    return skills, examples, matched


def profile_kit(boards: list[str], target: str, facts: dict | None = None) -> dict:
    facts = public_facts() if facts is None else facts
    skills, examples, _ = ranked(facts, target)
    headline = facts.get("headline") or " · ".join(skills[:4])
    summary = facts.get("summary") or ""
    if not (headline or summary or examples):
        raise ValueError("Add a headline, skills or examples to your profile first.")
    result = {}
    for board in boards:
        url, title_field, summary_field = BOARDS[board]
        highlights = "\n".join(f"• {item}" for item in examples[:3 if board == "LinkedIn" else 2])
        fields = {
            title_field: headline,
            summary_field: "\n\n".join(filter(None, [summary, highlights])),
            "Skills": ", ".join(skills[:15 if board == "Naukri" else 10]),
        }
        if board == "LinkedIn":
            opening = f"I'm looking for {target.strip()} roles." if target.strip() else "I'm exploring new opportunities."
            proof = f"One example of my work\n\n{examples[0]}" if examples else summary
            fields["Post draft"] = "\n\n".join(filter(None, (
                opening, proof, "If your team is hiring, I'd love to hear what you're building.",
            )))
        result[board] = {"url": url, "fields": {k: v for k, v in fields.items() if v}}
    return result
