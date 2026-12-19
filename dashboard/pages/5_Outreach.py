"""Review job-specific contact evidence, write drafts and optionally use Gmail."""

from __future__ import annotations

from urllib.parse import quote, urlencode, urlsplit

import streamlit as st

import api_client as api
from theme import inject_theme, page_header

st.set_page_config(page_title="Outreach · jobctl", page_icon="✉️", layout="wide")
inject_theme()
page_header("outreach", cmd="outreach --review",
            subtitle="Build a note around one piece of relevant work. Each delivery needs your review.")


def action(fn, *args, **kwargs):
    try:
        result = fn(*args, **kwargs)
        if result.get("method") == "template_fallback":
            st.session_state["outreach_notice"] = "AI was unavailable or incomplete. Used the local template."
        st.rerun()
    except api.APIError as exc:
        st.error(str(exc))


def show_leads(leads):
    if not any(leads.values()):
        st.caption("No public contact details found here.")
    for person in leads["people"]:
        st.text(f"{person['name']} · {person['title']}")
    for email in leads["emails"]:
        st.code(email, language=None)
    for link in leads["linkedin"]:
        st.link_button(link, link)


def gmail_controls(draft, sender, recipient, subject, body, allow_send):
    """Bind confirmation to the exact on-screen values, including the connected account."""
    st.text(f"From   {sender}\nTo     {recipient or 'Add a contact email first'}")
    if not recipient:
        return
    if body != draft["draft_text"] or subject != draft["subject"] or draft["status"] == "needs_owner_input":
        st.caption("Review the message and save your edits before using Gmail.")
        return
    payload = {"sender": sender, "recipient": recipient, "body": body, "subject": subject}
    endpoint = f"/outreach/{draft['job_id']}/draft/{draft['id']}/gmail"
    if st.button("Create a draft in Gmail", key=f"gmail_draft_{draft['id']}"):
        action(api._req, "POST", endpoint, json={**payload, "confirm": "CREATE GMAIL DRAFT"})
    if allow_send:
        approved = st.checkbox("I verified the recipient and reviewed the exact message above.",
                               key=f"confirm_{draft['id']}_{hash(tuple(payload.values()))}")
        if st.button("Send this email now", disabled=not approved, key=f"gmail_send_{draft['id']}"):
            action(api._req, "POST", endpoint, json={**payload, "confirm": "SEND EMAIL"})
    else:
        st.caption("Direct sending is off. Set GMAIL_ALLOW_SEND=true in .env and restart to enable it.")


try:
    rows = api.outreach_overview()
except api.APIError as exc:
    st.error(str(exc))
    st.stop()

with st.expander("Gmail connection"):
    try:
        gmail = api._req("GET", "/outreach/gmail/status")
    except api.APIError:
        gmail = {"connected": False, "error": "Gmail requires a local backend on localhost."}
    if gmail.get("connected"):
        st.text(f"Connected account · {gmail['sender']}")
        st.caption("A Gmail draft stays in Gmail for editing and sending there.")
    else:
        if gmail.get("error"):
            st.warning(gmail["error"])
        st.write("Enable the Gmail API and save a Desktop OAuth client in "
                 "`data/gmail-client.json`. Run this on the backend computer and refresh.")
        st.code("python -m backend.outreach.gmail connect", language="bash")
        st.caption("Google grants permission to manage drafts and send mail. Direct sending starts disabled.")

if not rows:
    st.info("Recommended, applied and review jobs appear here once discovery has run.")
    st.stop()

rows.sort(key=lambda row: -(row.get("fit_score") or 0))
labels = {
    row["job_id"]: f"{row['title']} · {row['company']} · {row['drafts']} drafts · #{row['job_id']}"
    for row in rows
}
job_id = st.selectbox("Choose a job", list(labels), format_func=labels.get)
try:
    data = api.get_outreach(job_id)
except api.APIError as exc:
    st.error(str(exc))
    st.stop()

contact = data["contact"] or {}
recipient = contact.get("email") or ""
linkedin = contact.get("linkedin_url") or ""
if "outreach_notice" in st.session_state:
    st.warning(st.session_state.pop("outreach_notice"))

left, right = st.columns([1, 1.3])
with left, st.container(border=True):
    st.subheader("Recipient")
    st.caption(f"Source · {contact.get('source', 'unknown')}   /   Confidence · {contact.get('confidence', 'none')}")
    st.link_button("Find recruiters on LinkedIn", data["search"])
    if data["url"].startswith("https://"):
        st.link_button("Open posting", data["url"])
    with st.expander("Check contact evidence"):
        st.caption("Verify each address and profile. They may refer to different people.")
        show_leads(data["leads"])
        if st.button("Scan public ATS posting", key=f"scan_{job_id}"):
            try:
                st.session_state[f"leads_{job_id}"] = api._req("POST", f"/outreach/{job_id}/scan")
            except api.APIError as exc:
                st.error(str(exc))
        if f"leads_{job_id}" in st.session_state:
            st.caption("Public listing")
            show_leads(st.session_state[f"leads_{job_id}"])
    with st.form(f"contact_form_{job_id}"):
        name = st.text_input("Name", value=contact.get("name") or "")
        title = st.text_input("Title", value=contact.get("title") or "")
        url = st.text_input("LinkedIn profile", value=linkedin)
        email = st.text_input("Email", value=recipient)
        if st.form_submit_button("Save contact"):
            action(api.set_outreach_contact, job_id, name=name, title=title, linkedin_url=url, email=email)

with right, st.container(border=True):
    st.subheader("Write an introduction")
    st.caption("Save the contact on the left first. Each run adds three drafts to this job.")
    notes = st.text_area("Relevant detail from their profile", key=f"notes_{job_id}",
                         max_chars=1000, placeholder="I saw your team is moving its API to Python.")
    use_ai = st.radio("Writing mode", ["Local template", "AI assistant"], horizontal=True) == "AI assistant"
    template = ""
    if use_ai:
        st.caption("Sends public résumé facts, job text, recipient name, title and this note to the selected model.")
    else:
        template = st.text_area("Reusable email and LinkedIn template", value=data["template"],
                                height=215, max_chars=4000, key="outreach_template")
        st.caption("Available fields")
        st.code("{first_name} {contact_title} {company} {role} {intro}\n"
                "{context} {proof} {skills} {name}", language=None)
        if st.button("Save template for future jobs", help="Clear and save to restore the built-in template."):
            action(api._req, "PUT", "/outreach/templates/default", json={"template": template})
    if st.button("Prepare drafts", type="primary"):
        with st.spinner("Writing the drafts…"):
            action(api._req, "POST", f"/outreach/{job_id}/regenerate", timeout=api.LLM_TIMEOUT,
                   json={"template": template, "notes": notes, "use_ai": use_ai})

if not data["drafts"]:
    st.stop()

st.subheader("Review and deliver")
channels = {"email": "Email", "linkedin_connection": "Connection note", "linkedin_message": "LinkedIn message"}
for tab, channel in zip(st.tabs(list(channels.values())), channels):
    with tab:
        history = [d for d in data["drafts"] if d["channel"] == channel]
        if not history:
            st.caption("Prepare new drafts to add this channel.")
            continue
        draft = st.selectbox("Version", history, key=f"versions_{job_id}_{channel}_{history[0]['id']}",
                             format_func=lambda d: f"#{d['id']} · {d['generated_at'][:16]} UTC · {d['status']}")
        did = draft["id"]
        state = draft["status"]
        locked = state not in ("draft", "edited", "needs_owner_input")
        if state == "needs_owner_input":
            st.warning("Check the match and wording. Add a relevant example or edit the message before delivery.")
        if state in ("gmail_sending", "gmail_drafting", "delivery_uncertain"):
            st.warning("Awaiting confirmation. Check Sent and Drafts in Gmail before taking another action.")
        if state == "gmail_drafted":
            st.success("Draft created in Gmail. Edit and send that copy in Gmail.")
            st.link_button("Open Gmail drafts", "https://mail.google.com/mail/#drafts")
        if state == "sent":
            st.success(f"Recorded as sent on {draft['sent_at'][:10]}.")
        subject = None
        if channel == "email":
            subject = st.text_input("Subject", value=draft["subject"] or "", key=f"subject_{did}", disabled=locked)
        body = st.text_area("Message", value=draft["draft_text"], height=180, key=f"body_{did}", disabled=locked)
        st.caption(f"{len(body)} characters")
        with st.expander("Copy text", expanded=channel != "email"):
            st.code(body, language=None)
        actions = st.columns(4)
        with actions[0]:
            if not locked and st.button("Save edits", key=f"save_{did}"):
                action(api.save_outreach_draft, job_id, did, body, subject)
        with actions[1]:
            if channel == "email" and not locked:
                query = urlencode({"subject": subject, "body": body}, quote_via=quote)
                st.link_button("Email app", f"mailto:{quote(recipient, safe='@')}?{query}")
            elif channel != "email" and urlsplit(linkedin).hostname in ("www.linkedin.com", "linkedin.com"):
                st.link_button("Connect on LinkedIn" if channel == "linkedin_connection" else "Message on LinkedIn", linkedin)
        with actions[2]:
            if (not locked or state in ("gmail_drafted", "delivery_uncertain")) and st.button(
                    "I sent this", key=f"sent_{did}", help="Record an external send only."):
                action(api.mark_draft_sent, job_id, did)
        with actions[3]:
            if (not locked or state == "delivery_uncertain") and st.button("Skip", key=f"skip_{did}"):
                action(api.skip_draft, job_id, did)
        if channel == "email" and gmail.get("connected") and not locked:
            gmail_controls(draft, gmail["sender"], recipient, subject, body, gmail.get("allow_send"))
