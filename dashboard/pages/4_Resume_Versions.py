"""Resume Versions — view and download every JD-tailored resume per job."""

from __future__ import annotations

import streamlit as st

import api_client as api
from theme import inject_theme, page_header

st.set_page_config(page_title="Resume Versions · jobctl", page_icon="📄", layout="wide")
inject_theme()

page_header("resume versions", cmd="ls data/resumes/ --per-job",
            subtitle="Every resume the system has generated, per job.")

try:
    jobs = api.list_jobs(limit=2000)
except api.APIError as exc:
    st.error(str(exc))
    st.stop()

if not jobs:
    st.info("No jobs discovered yet — run **Discover jobs now** from the home page first.",
            icon="📄")
    st.stop()

job_by_id = {j["id"]: j for j in jobs}
job_id = st.selectbox(
    "Choose a job",
    options=list(job_by_id.keys()),
    format_func=lambda i: f"#{i} · {job_by_id[i]['title']} — {job_by_id[i]['company']}",
)

if st.button("Build one-page CV", type="primary"):
    try:
        res = api.tailor_resume(job_id)
        st.success(f"Saved version #{res['resume_version_id']}.")
    except api.APIError as exc:
        st.error(str(exc))

st.divider()

try:
    versions = api.list_job_resumes(job_id)
except api.APIError as exc:
    st.error(str(exc))
    st.stop()

if not versions:
    st.info("No resume versions for this job yet — generate one above.", icon="📄")
    st.stop()

import os as _os
for v in versions:
    badge = "compiled ✓" if v.get("compiled") else "tex only — compile failed, install tectonic/pdflatex"
    fname = _os.path.basename(v.get("pdf_path") or "") or f"job_{job_id}_resume_v{v['id']}.tex"
    with st.container(border=True):
        st.markdown(
            f'<span class="ja-file">{fname}</span>  '
            f'<span class="ja-file dim">· v{v["id"]} · {v["generated_at"][:19]} · {badge}</span>',
            unsafe_allow_html=True,
        )
        if v.get("compiled"):
            st.link_button("Download PDF", api.resume_download_url(v["id"]))
        if v.get("has_letter"):
            st.link_button("Download cover letter", api.resume_download_url(v["id"]).replace("resume-download", "cover-letter"))
        if v["tex_chars"] and st.button("View legacy LaTeX", key=f"tex_{v['id']}"):
            st.code(api.get_resume_version(v["id"])["tex_content"], language="latex")
