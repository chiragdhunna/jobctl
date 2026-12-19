"""Recommended — the jobs worth applying to next, best fit first.

Each row leads with the signature score chip (fit strength at a glance), then the
posting details, a link to apply, a one-click tailored resume, and a tick to
record that you've applied. The score chip's colour + band label encode 60-vs-95
as visual weight — the whole point of the tool.
"""

from __future__ import annotations

from html import escape

import streamlit as st

import api_client as api
from theme import inject_theme, page_header, render_fit_score_bar, status_pill

st.set_page_config(page_title="Recommended · jobctl", page_icon="▮", layout="wide")
inject_theme()

page_header(
    "recommended",
    cmd="recommended --sort=fit-score --desc",
    subtitle="Highest-fit first. Open the posting, grab your tailored resume, apply, tick it off.",
)

# --- Controls --------------------------------------------------------------- #
c1, c2, c3, c4 = st.columns([1.3, 1, 1, 1.4])
with c1:
    min_score = st.slider("Minimum fit score", 0, 100, 0, step=5,
                          help="Hide anything scored below this")
with c2:
    show_done = st.checkbox("Include applied / skipped", value=False)
with c3:
    limit = st.selectbox("Show top", [10, 25, 50], index=0)
with c4:
    search = st.text_input("Search title or company", "", placeholder="e.g. backend, Stripe")

a, b, c = st.columns(3)
age = a.number_input("Maximum age in hours · 0 for any", 0, 87600, 0)
undated = b.checkbox("Include undated posts", value=True)
if c.button("Re-rank open jobs", width="stretch"):
    try:
        st.success(api.score_new(refresh=True))
    except api.APIError as exc:
        st.error(str(exc))

try:
    jobs = api.get_recommended(min_score=min_score or None, include_done=show_done, limit=int(limit),
                               max_age_hours=age, include_undated=undated, search=search)
except api.APIError as exc:
    st.error(str(exc))
    st.stop()

sources = sorted({j["source"] for j in jobs})
if sources:
    picked = st.multiselect("Sources", sources, default=sources)
    jobs = [j for j in jobs if j["source"] in picked]

# --- Empty state (an invitation to act, not a dead end) --------------------- #
if not jobs:
    st.info("Start discovery on the home page or broaden your filters.")
    st.stop()

n_rec = sum(1 for j in jobs if j.get("recommended"))
st.caption(f"{len(jobs)} shown · {n_rec} at or above your recommend threshold")
st.write("")

RENDER_CAP = 60
for j in jobs[:RENDER_CAP]:
    with st.container(border=True):
        left, right = st.columns([1.4, 5.6], gap="medium")
        with left:
            # The signature element: same bar, same place, every page.
            st.markdown(render_fit_score_bar(j.get("fit_score")), unsafe_allow_html=True)
        with right:
            st.markdown(
                f'<span class="ja-title">{escape(j["title"])}</span> '
                f'<span class="ja-meta">·</span> '
                f'<span class="ja-company">{escape(j["company"])}</span>',
                unsafe_allow_html=True,
            )
            loc = j.get("location") or "location n/a"
            salary = f' · 💰 {j["salary_range"]}' if j.get("salary_range") else ""
            st.markdown(
                f'<span class="ja-meta">{escape(loc)} · via {escape(j["source"])}{escape(salary)} · {j["posted_at"][:10] if j.get("posted_at") else "Date unknown"}</span> '
                f'{status_pill(j["status"])}',
                unsafe_allow_html=True,
            )
            details = j.get("score_details") or {}
            if details.get("reasoning"):
                st.markdown(f'<div class="ja-reason">{escape(details["reasoning"])}</div>',
                            unsafe_allow_html=True)

            bcols = st.columns([1.1, 1.3, 1.2, 1.1, 0.9])
            with bcols[0]:
                st.link_button("🔗 Open posting", j["url"] or "#", width="stretch")
            with bcols[1]:
                if st.button("Tailor CV", key=f"tailor_{j['id']}", width="stretch"):
                    try:
                        packet = api._req("POST", "/studio/packet", json={"job_id": j["id"]})
                        st.session_state[f"rv_{j['id']}"] = packet["resume_version_id"]
                        st.session_state[f"letter_{j['id']}"] = packet["cover_letter"]
                    except api.APIError as exc:
                        st.error(str(exc))
            with bcols[2]:
                if st.button("Show JD", key=f"jd_{j['id']}", width="stretch"):
                    try:
                        st.session_state[f"jd_{j['id']}"] = api.get_job(j["id"])["description_raw"]
                    except api.APIError as exc:
                        st.error(str(exc))
            with bcols[3]:
                if j["status"] == "applied":
                    if st.button("↩ Not applied", key=f"undo_{j['id']}", width="stretch"):
                        try:
                            api.unmark_applied(j["id"]); st.rerun()
                        except api.APIError as exc:
                            st.error(str(exc))
                elif st.button("✓ I applied", key=f"applied_{j['id']}", width="stretch",
                               help="Record that you submitted this application"):
                    try:
                        api.mark_applied(j["id"]); st.rerun()
                    except api.APIError as exc:
                        st.error(str(exc))
            with bcols[4]:
                if j["status"] != "applied" and st.button("Skip this job", key=f"skip_{j['id']}",
                                                           width="stretch", help="Hide it from the list"):
                    try:
                        api.set_job_status(j["id"], "skipped"); st.rerun()
                    except api.APIError as exc:
                        st.error(str(exc))

            if letter := st.session_state.get(f"letter_{j['id']}"):
                with st.expander("Cover letter", expanded=True):
                    st.text(letter)
            if jd := st.session_state.get(f"jd_{j['id']}"):
                with st.expander("Job description", expanded=True):
                    st.text(jd)
            if details.get("matched_skills") or details.get("gaps"):
                with st.expander("Why this score"):
                    if letter := st.session_state.get(f"letter_{j['id']}"):
                with st.expander("Cover letter", expanded=True):
                    st.text(letter)
            if jd := st.session_state.get(f"jd_{j['id']}"):
                with st.expander("Job description", expanded=True):
                    st.text(jd)
            if details.get("matched_skills"):
                        st.markdown("**You match:** " + ", ".join(details["matched_skills"][:12]))
                    if details.get("gaps"):
                        st.markdown("**Gaps to address:** " + ", ".join(details["gaps"][:8]))

            rv_id = st.session_state.get(f"rv_{j['id']}") or j.get("resume_version_id")
            if rv_id:
                st.link_button("Download résumé PDF", api.resume_download_url(rv_id))
