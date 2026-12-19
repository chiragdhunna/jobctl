"""Applied — the applications you've marked as submitted.

Each row carries a pipeline-stage trail (discovered → scored (NN) → tailored →
applied) — a real sequence this job actually moved through, not decoration.
"""

from __future__ import annotations

from html import escape
import pandas as pd
import streamlit as st

import api_client as api
from theme import (
    inject_theme,
    page_header,
    render_fit_score_bar,
    stage_trail,
    status_pill,
)

st.set_page_config(page_title="Applied · jobctl", page_icon="▮", layout="wide")
inject_theme()

page_header("applied", cmd="history --applied --by=date",
            subtitle="Confirmed submissions and attempts that need your review.")

try:
    apps = api.list_applications()
except api.APIError as exc:
    st.error(str(exc))
    st.stop()

if not apps:
    st.info(
        "Nothing applied yet. On the **recommended** page: open a posting, send "
        "your application, then hit **✓ I applied** — it lands here with its "
        "full pipeline trail.",
    )
    st.stop()

df = pd.DataFrame(apps)
if "submitted_at" in df.columns:
    df["submitted_at"] = pd.to_datetime(df["submitted_at"], errors="coerce")

m = st.columns(3)
m[0].metric("Confirmed submissions", int((df["status"] == "submitted").sum()))
m[1].metric("Companies", df["company"].nunique())
m[2].metric("Sources used", df["platform"].nunique())
st.write("")

# --- Filters ---------------------------------------------------------------- #
c1, c2, c3 = st.columns(3)
platforms = sorted(p for p in df["platform"].dropna().unique())
statuses = sorted(s for s in df["status"].dropna().unique())
with c1:
    sel_platforms = st.multiselect("Source", platforms, default=platforms)
with c2:
    sel_statuses = st.multiselect("Status", statuses, default=statuses)
with c3:
    date_range = st.date_input("Applied between", value=())

mask = df["platform"].isin(sel_platforms) & df["status"].isin(sel_statuses)
if isinstance(date_range, tuple) and len(date_range) == 2 and df["submitted_at"].notna().any():
    start, end = date_range
    mask &= df["submitted_at"].dt.date.between(start, end)

view = df[mask].sort_values("submitted_at", ascending=False)
st.caption(f"{len(view)} application(s)")

# --- Cards with the earned stage trail --------------------------------------- #
for _, row in view.head(50).iterrows():
    r = row.to_dict()
    fit = r.get("fit_score")
    with st.container(border=True):
        # Trail: real stages this job actually passed through, in real order.
        scored_label = f"scored ({fit:.0f})" if pd.notna(fit) and fit is not None else "scored"
        trail = stage_trail([
            ("discovered", True),
            (scored_label, pd.notna(fit) and fit is not None),
            ("tailored", bool(r.get("resume_version_id"))),
            ("applied", r.get("status") == "submitted"),
        ])
        st.markdown(trail, unsafe_allow_html=True)
        left, right = st.columns([1.4, 5.6], gap="medium")
        with left:
            st.markdown(render_fit_score_bar(fit if pd.notna(fit) else None),
                        unsafe_allow_html=True)
        with right:
            when = r["submitted_at"].strftime("%Y-%m-%d") if pd.notna(r.get("submitted_at")) else "—"
            st.markdown(
                f'<span class="ja-title">{escape(str(r.get("title")))}</span> '
                f'<span class="ja-meta">·</span> <span class="ja-company">{escape(str(r.get("company")))}</span><br>'
                f'<span class="ja-meta">{when} · via {r.get("platform")}</span> '
                f'{status_pill(r.get("status", ""))}',
                unsafe_allow_html=True,
            )
            if r.get("platform_response_notes"):
                st.markdown(f'<span class="ja-reason">{escape(str(r["platform_response_notes"]))}</span>',
                            unsafe_allow_html=True)
            cols = st.columns([1.2, 4])
            if r.get("url"):
                cols[0].link_button("Open posting", r["url"], width="stretch")
            if r.get("custom_answers"):
                with st.expander("Answers you submitted"):
                    st.json(r["custom_answers"])

            if r["status"] == "pending_review":
                with st.expander("Resolve this attempt"):
                    st.caption("Stop the worker. Check the employer site and email first. Add any missing answers in CV Studio before allowing another attempt.")
                    decision = st.radio("What did you find?", [
                        "Submitted", "Not submitted · retry on a future run", "Not submitted · skip"],
                        index=None, key=f"resolve_{r['id']}")
                    verified = st.checkbox("I checked the actual application status.", key=f"checked_{r['id']}")
                    if st.button("Save decision", key=f"save_{r['id']}", disabled=not verified or not decision):
                        code = "submitted" if decision == "Submitted" else "retry" if "retry" in decision else "skip"
                        try:
                            api._req("POST", f"/applications/{r['id']}/resolve",
                                     json={"verified_on_portal": True, "decision": code})
                            st.rerun()
                        except api.APIError as exc:
                            st.error(str(exc))
