"""Streamlit'te API durumunu ve yeni kurs sayfasını sunar."""

import streamlit as st

from dokuders.ui.courses import api, render_courses


def render_health() -> None:
    """Ana sayfada API'nin hazırlık durumunu gösterir."""
    st.title("dokuders")
    st.json(api("GET", "/health", allow_degraded=True))


st.set_page_config(page_title="dokuders")
st.navigation([
    st.Page(render_health, title="Durum"),
    st.Page(render_courses, title="Yeni kurs", url_path="yeni-kurs"),
]).run()
