"""Prepare public profile edits and a LinkedIn post for review on each site."""

import streamlit as st

import api_client as api
from theme import inject_theme, page_header

st.set_page_config(page_title="Board profiles · jobctl", page_icon="📌", layout="wide")
inject_theme()
page_header("board profiles", cmd="profiles --prepare",
            subtitle="Select job boards to prepare copy from your saved résumé. Review and publish on each site.")
try:
    boards = api._req("GET", "/outreach/profiles/boards")
except api.APIError as exc:
    st.error(str(exc))
    st.stop()

with st.form("profile_kit"):
    selected = st.multiselect("Boards", boards, default=["LinkedIn"])
    target = st.text_input("Target role", max_chars=120, placeholder="Python backend engineer")
    st.caption("Selects relevant examples locally. Contact fields, preferences and screening answers stay private.")
    if st.form_submit_button("Prepare profile updates", type="primary"):
        if not selected:
            st.warning("Choose at least one board.")
        else:
            try:
                kit = api._req("POST", "/outreach/profiles/prepare", json={"boards": selected, "target": target})
                st.session_state["board_kit"] = kit
            except api.APIError as exc:
                st.error(str(exc))

kit = st.session_state.get("board_kit")
if kit:
    for tab, (board, content) in zip(st.tabs(list(kit)), kit.items()):
        with tab:
            st.link_button(f"Open {board} profile", content["url"])
            for field, value in content["fields"].items():
                st.markdown(f"**{field}**")
                st.code(value, language=None)
                if field == "Post draft":
                    st.link_button("Open LinkedIn feed to share", "https://www.linkedin.com/feed/")
            packet = "\n\n".join(f"{k}\n{v}" for k, v in content["fields"].items())
            st.download_button(f"Save {board} copy", packet, file_name=f"{board.lower()}-profile.txt",
                               mime="text/plain")
