"""Private profile editor, role evidence and one-page application packets."""

from __future__ import annotations

import base64
from copy import deepcopy

import pandas as pd
import streamlit as st

import api_client as api
from theme import inject_theme, page_header

st.set_page_config(page_title="CV Studio · jobctl", page_icon="📄", layout="wide")
inject_theme()
page_header("CV Studio", subtitle="Choose the strongest evidence from your résumé for each role. Runs locally.")


def _items(text, sep=","):
    return [v.strip() for v in text.split(sep) if v.strip()]


def _pairs(label, value, columns, *, as_list=False):
    st.markdown(f"**{label}**")
    rows = [(k, ", ".join(v) if as_list else v) for k, v in value.items()]
    frame = pd.DataFrame(rows or [("", "")], columns=columns)
    edited = st.data_editor(frame, hide_index=True, num_rows="dynamic", width="stretch", key=label)
    pairs = {}
    for k, v in edited.fillna("").astype(str).itertuples(index=False, name=None):
        if k.strip() and v.strip():
            pairs[k.strip()] = _items(v) if as_list else v.strip()
    return pairs


def _fields(row, labels, key):
    for col, (field, label) in zip(st.columns(len(labels)), labels):
        row[field] = col.text_input(label, row.get(field, ""), key=f"{key}_{field}")


def _entries(section, rows):
    updated = []
    label = {"experience": "position", "projects": "project", "education": "qualification"}[section]
    for i, row in enumerate(rows):
        key = f"studio_{section}_{i}"
        header = row.get("title") or row.get("name") or row.get("degree")
        with st.expander(header or f"New {label}", expanded=not header):
            if section == "projects":
                _fields(row, [("name", "Project name"), ("link", "Public URL")], key)
                row["tech"] = _items(st.text_input("Technologies, comma separated", ", ".join(row.get("tech", [])), key=key + "_tech"))
                row["description"] = st.text_area("What did you build?", row.get("description", ""), key=key + "_desc")
            else:
                names = [("company", "Employer"), ("title", "Job title")] if section == "experience" else [
                    ("institution", "Institution"), ("degree", "Qualification")
                ]
                _fields(row, names, key)
                _fields(row, [("start", "Start (YYYY-MM)"), ("end", "End (YYYY-MM or Present)"), ("location", "Location")], key)
                if section == "experience":
                    bullets = st.text_area(
                        "What did you achieve? One complete bullet per line.",
                        "\n".join(row.get("highlights", [])), height=200, key=key + "_highlights"
                    )
                    row["highlights"] = _items(bullets, "\n")
                else:
                    _fields(row, [("details", "Details")], key)
            if not st.checkbox(f"Remove this {label} when saving", key=key + "_remove"):
                updated.append(row)
    add = st.form_submit_button(f"+ Add {label}")
    return updated, add


def _edit(profile):
    st.caption("Saved locally in data/profile.json. Leave unknown fields blank. Never enter passwords or one-time codes.")
    with st.expander("Import a PDF or text résumé", expanded=False):
        st.caption("Extract text, contact details and skills from your current skill list. Review the results and add work history below.")
        upload = st.file_uploader("Text PDF or UTF-8 text · up to 3 MB", type=["pdf", "txt"])
        if st.button("Preview suggestions", disabled=upload is None):
            st.session_state.studio_import = api._req(
                "POST", "/studio/import", files={"file": (upload.name, upload.getvalue())}
            )
        if preview := st.session_state.get("studio_import"):
            st.text_area("Source text for reference", preview["text"], height=225, disabled=True)
            st.json({k: v for k, v in preview["suggestions"].items() if v and k != "preferences"})
            if st.button("Start a fresh form with these suggestions", help="Replaces unsaved edits only. No facts are confirmed."):
                st.session_state.studio_edit = preview["suggestions"]
                _reset_fields()
                st.rerun()
    p = deepcopy(st.session_state.get("studio_edit", profile))
    with st.form("studio", enter_to_submit=False):
        st.subheader("01  ·  Contact details")
        _fields(p, [("name", "Name on your CV"), ("first_name", "Given name"), ("last_name", "Family name")], "studio")
        _fields(p, [("email", "Application email"), ("phone", "Phone with country code"), ("location", "Location on your CV")], "studio")
        _fields(p, [("city", "City"), ("country", "Country of residence"), ("postal_code", "Postal code")], "studio")
        p["links"] = _pairs("Public links", p["links"], ["Site (linkedin, github, portfolio)", "Full URL"])
        st.subheader("02  ·  Skills and evidence")
        p["headline"] = st.text_input("Professional headline", p["headline"], key="studio_headline")
        p["summary"] = st.text_area("Short professional summary", p["summary"], key="studio_summary")
        p["skills"] = _pairs("Skills", p["skills"], ["Group", "Skills, comma separated"], as_list=True)
        p["certifications"] = _items(st.text_area(
            "Certifications, one per line", "\n".join(p["certifications"]), key="studio_certs"
        ), "\n")
        additions = []
        for section in ("experience", "projects", "education"):
            st.markdown(f"**{section.title()}**")
            p[section], add = _entries(section, p[section])
            if add:
                additions.append(section)
        st.subheader("03  ·  Screening questions")
        st.caption("These fields stay off your CV. Record sponsorship answers for each country as separate exact questions.")
        p["work_authorization"] = st.text_input("Work authorization and sponsorship notes", p["work_authorization"], key="studio_auth")
        prefs = p["preferences"]
        left, right = st.columns(2)
        prefs["notice_period"] = left.text_input("Notice period", prefs["notice_period"], key="studio_notice")
        prefs["expected_salary_lpa"] = right.number_input(
            "Expected annual salary in lakh INR", min_value=0.0, value=prefs["expected_salary_lpa"], key="studio_salary"
        )
        for col, key, label in [
            (left, "willing_to_relocate", "Willing to relocate?"), (right, "remote_ok", "Open to remote roles?")
        ]:
            options = [None, True, False]
            prefs[key] = col.selectbox(
                label, options, index=options.index(prefs[key]),
                format_func=lambda v: {None: "Unanswered", True: "Yes", False: "No"}[v], key="studio_" + key,
            )
        st.caption("Enter complete labels, including country and units where relevant. Avoid answers that change by employer.")
        suggested = {
            "Are you legally authorized to work in India?": "",
            "Are you legally authorized to work in the United Kingdom?": "",
            "Will you now or in the future require visa sponsorship to work in the United Kingdom?": "",
            "When can you start?": "",
            "Which languages do you speak?": "",
        }
        p["answers"] = _pairs(
            "Exact application answers", {**suggested, **p["answers"]},
            ["Question as shown on the form", "Your approved answer"],
        )
        st.divider()
        p["verified"] = st.checkbox(
            "I reviewed every entry. These are my own accurate facts and answers.", key="studio_confirm"
        )
        save = st.form_submit_button("Save profile", type="primary")
        st.caption("Saving without confirmation creates a draft and pauses use of these facts in applications.")
    if additions:
        p[additions[0]].append({})
        st.session_state.studio_edit = p
        _reset_fields()
        st.rerun()
    if save:
        result = api._req("PUT", "/studio/profile", json=p)
        _reset_fields()
        for k in ("studio_edit", "studio_import", "studio_packet"):
            st.session_state.pop(k, None)
        st.session_state.studio_saved = "Confirmed profile saved." if result["verified"] else "Draft saved. Review your facts before applying."
        st.rerun()


def _reset_fields():
    # Clear widget state on the next run, before the form widgets are mounted.
    st.session_state.studio_reset = True


def _build():
    source = st.radio("Job source", ["Paste a description", "Saved job"], horizontal=True)
    if source == "Saved job":
        jobs = {j["id"]: j for j in api.list_jobs(limit=500)}
        if not jobs:
            st.info("No saved jobs yet. Paste a description to get started.")
            return
        selected = st.selectbox("Recent jobs", list(jobs), format_func=lambda i: f"{jobs[i]['title']} · {jobs[i]['company']}")
        body = {"job_id": selected}
        st.caption("This will also save the PDF to Resume Versions.")
    else:
        a, b = st.columns(2)
        body = {
            "title": a.text_input("Target role"),
            "company": b.text_input("Company"),
            "description": st.text_area("Job description", height=220, max_chars=100_000),
        }
    body["use_ai"] = st.checkbox("Ask the configured model to rank my existing achievements", value=False)
    if body["use_ai"]:
        st.caption("This shares job text, achievements, project descriptions and certifications with the configured provider. The model can only select entries.")
    if st.button("Build CV and cover letter", type="primary"):
        st.session_state.studio_packet = (body, api._req("POST", "/studio/packet", json=body, timeout=api.LLM_TIMEOUT))
    previous, packet = st.session_state.get("studio_packet", ({}, None))
    if not packet or previous != body:
        return
    st.divider()
    st.caption(packet["method"])
    if packet["matched_skills"]:
        st.caption("Matching skills · " + ", ".join(packet["matched_skills"]))
    else:
        st.warning("No direct skill matches found. Check the role and your profile before applying.")
    a, b, c = st.columns(3)
    a.download_button("One-page CV · PDF", base64.b64decode(packet["pdf_base64"]), "CV.pdf", "application/pdf")
    if packet["letter_base64"]:
        b.download_button(
            "Cover letter · PDF", base64.b64decode(packet["letter_base64"]), "Cover letter.pdf", "application/pdf"
        )
    else:
        st.warning("The letter could not fit on a single page with the available fonts. Review the text before sending.")
    c.download_button("Cover letter · TXT", packet["cover_letter"], "Cover letter.txt", "text/plain")
    with st.expander("Read the selected CV text"):
        st.text(packet["text"])
    st.markdown("**Cover letter**")
    st.text(packet["cover_letter"])
    with st.expander("Optional second opinion in ChatGPT or Claude"):
        st.caption("Review and redact before copying. Includes employment history and job text. No data is sent automatically.")
        st.code(packet["review_prompt"], language=None)


def _roles(roles):
    st.caption("Scores reflect skill coverage. A skill demonstrated at work or on a project counts more than one listed alone.")
    if not roles:
        st.info("Add job titles, technologies and achievements to find role matches.")
    for item in roles:
        with st.container(border=True):
            st.markdown("**" + item["role"] + "**")
            st.progress(item["score"] / 100, text=f"{item['score']}/100 · " + "  ·  ".join(item["evidence"]))


try:
    if st.session_state.pop("studio_reset", False):
        for k in list(st.session_state):
            if k in ("Skills", "Public links", "Exact application answers") or (
                k.startswith("studio_") and k not in ("studio_edit", "studio_import", "studio_saved")
            ):
                del st.session_state[k]
    state = api._req("GET", "/studio/profile")
    if message := st.session_state.pop("studio_saved", None):
        st.success(message)
    verified = state["profile"]["verified"]
    if not verified:
        st.info("Review your imported résumé and confirm the facts before generating a CV or applying.")
    areas = ["My profile", "Role matches", "Build a CV"]
    area = st.radio("Workspace", areas, index=2 if verified else 0, horizontal=True, label_visibility="collapsed", key="cv_area")
    if area == areas[0]:
        _edit(state["profile"])
    elif area == areas[1]:
        _roles(state["roles"])
    elif verified:
        _build()
    else:
        st.warning("Confirm your profile first.")
except api.APIError as exc:
    st.error(str(exc))
