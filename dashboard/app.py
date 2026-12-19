"""Local control center. The live indicator only polls lightweight SQL aggregates."""
from urllib.parse import quote_plus

import streamlit as st

import api_client as api
from theme import inject_theme, page_header

st.set_page_config(page_title="jobctl · Control center", page_icon="▮", layout="wide")
inject_theme()
page_header("jobctl", cmd="search · match · apply", subtitle="Control your job search and see exactly what the worker is doing.")


@st.fragment(run_every=5)
def monitor():
    try:
        info = api._req("GET", "/worker", timeout=4)
    except api.APIError as exc:
        st.error(str(exc))
        return
    counts = info["counts"]
    active = info["running"]
    with st.container(border=True):
        left, right = st.columns([4, 1])
        badge = "STOPPING" if info["stopping"] else info["mode"].upper() if active else "OFF"
        left.markdown(f"### {badge} · {info['stage']}")
        if active and right.button("Stop worker", type="primary", width="stretch"):
            try:
                api._req("POST", "/worker/stop")
                st.rerun()
            except api.APIError as exc:
                st.error(str(exc))
        if info.get("next_run"):
            st.caption(f"Next cycle at {info['next_run'][:19].replace('T', ' ')} UTC")
        if info.get("latest"):
            st.write(info["latest"])
        if info["stopping"]:
            st.warning("Waiting for in-flight requests to finish. A submission already sent cannot be withdrawn.")
        cols = st.columns(5)
        cols[0].metric("Discovered", sum(counts.values()))
        for col, key, label in zip(cols[1:], ["new", "queued", "needs_review", "applied"],
                                   ["Unscored", "Recommended", "Review", "Applied"]):
            col.metric(label, counts.get(key, 0))
        if info.get("last_cycle"):
            with st.expander("Last cycle · sources and outcomes"):
                st.json(info["last_cycle"])


try:
    settings = api._req("GET", "/worker", timeout=5)
except api.APIError as exc:
    st.error("Start the local service with python jobctl.py")
    st.error(str(exc))
    st.stop()

monitor()
if not settings["verified"]:
    st.info("Review the facts and application answers in CV Studio. You can discover and rank jobs now.")
st.page_link("pages/8_CV_Studio.py", label="Open CV Studio", icon="📄")
st.markdown("#### Search preferences")
st.write(" · ".join(settings["roles"]))
st.caption(" · ".join(settings["locations"]) + f"  |  Minimum fit {settings['threshold']}  |  Every {settings['interval']} minutes")
choices = {"Discover and rank": "discover"}
if settings["verified"]:
    choices["Prepare PDFs locally"] = "preview"
    if not settings["dry_run"] and settings["portals"]:
        choices["Submit eligible applications"] = "live"
mode = choices[st.radio("Worker mode", list(choices), horizontal=True)]
if settings["dry_run"]:
    st.caption("Live mode is locked. Set AUTOMATION_DRY_RUN=false in .env and restart the API to unlock it.")
a, b = st.columns(2)
continuous = a.toggle("Repeat until stopped", value=True)
cap = b.number_input("Applications or PDFs per cycle", 1, 100, settings["cap"], disabled=mode == "discover")
age = a.number_input("Maximum posting age in hours · 0 for any", 0, 87600, 168, disabled=mode == "discover")
undated = b.checkbox("Include jobs without a posting date", value=False, disabled=mode == "discover")
platforms = settings["portals"]
confirm = False
if mode == "live":
    platforms = st.multiselect("Allowed application portals", platforms, default=platforms)
    st.warning("Live mode can upload personal data and submit forms using your saved profile. Unrecognized forms, verification and unconfirmed submissions go to review.")
    confirm = st.checkbox("I authorize jobctl to submit eligible applications on these portals for this run.")
elif mode == "preview":
    st.caption("Build missing CVs locally. No applications, uploads or messages.")
else:
    st.caption("Fetch public listings and rank open jobs locally. The age filter applies to preparation and submission.")
if st.button("Start worker", type="primary", disabled=mode == "live" and (not confirm or not platforms)):
    try:
        api._req("POST", "/worker/start", json=dict(mode=mode, platforms=platforms, confirm=confirm, cap=cap,
                 max_age_hours=age, include_undated=undated, continuous=continuous))
        st.rerun()
    except api.APIError as exc:
        st.error(str(exc))

with st.expander("Find jobs on LinkedIn, Indeed, Naukri and Instahyre"):
    query = st.text_input("Search term", value=next(iter(settings["roles"]), ""))
    place = st.text_input("Search location", value="India")
    role, loc = quote_plus(query), quote_plus(place)
    for col, (name, url) in zip(st.columns(4), {
        "LinkedIn": f"https://www.linkedin.com/jobs/search/?keywords={role}&location={loc}&sortBy=DD",
        "Indeed": f"https://in.indeed.com/jobs?q={role}&l={loc}&sort=date",
        "Naukri": f"https://www.naukri.com/{role.replace('+', '-')}-jobs-in-{loc.replace('+', '-')}",
        "Instahyre": "https://www.instahyre.com/candidate/opportunities/",
    }.items()):
        col.link_button(name, url)
    st.caption("Open your chosen board, then paste a listing below to rank it and prepare a CV.")

with st.expander("Add a posting from LinkedIn, Indeed or another site"):
    st.caption("Paste the original description. Imported jobs stay available for manual submission.")
    with st.form("posting"):
        url = st.text_input("HTTPS posting URL")
        title = st.text_input("Job title")
        company = st.text_input("Company")
        location = st.text_input("Location")
        posted = st.date_input("Date posted, if known", value=None)
        description = st.text_area("Job description")
        if st.form_submit_button("Save and rank"):
            try:
                st.write(api._req("POST", "/worker/import", json=dict(url=url, title=title, company=company,
                    location=location, description=description, posted=posted.isoformat() if posted else None)))
            except api.APIError as exc:
                st.error(str(exc))
