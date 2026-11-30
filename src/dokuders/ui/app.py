"""Streamlit arayüzünde API'nin healthcheck yanıtını gösterir."""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

import streamlit as st

# F01 arayüzü, kullanıcıya bağlı olduğu API'nin hazırlık durumunu gösterir.
st.set_page_config(page_title="dokuders")
st.title("dokuders")

api_url = os.getenv("API_URL", "http://api:8000").rstrip("/")
try:
    response = urlopen(f"{api_url}/health", timeout=5)
# API'nin 503 gibi durumlarda gönderdiği JSON ayrıntısını da arayüzde göster.
except HTTPError as error:
    response = error
# Kullanılabilir bir HTTP yanıtı yoksa JSON okumaya geçme.
except (URLError, TimeoutError):
    st.error("API is unavailable.")
    st.stop()

with response:
    st.json(json.load(response))
