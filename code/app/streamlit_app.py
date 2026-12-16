"""Streamlit app: Drive Reliability Explorer, with a quarterly report page and a question page.

This file only sets up the app: the shared sidebar and the page menu. The pages are in
code/app/pages/, and every Athena, model and S3 call is in code/scripts/.

Run from the project root, with the settings in .env:
    streamlit run code/app/streamlit_app.py
"""
import sys
from pathlib import Path

import streamlit as st  # builds a web page from a Python script

# Make code/scripts importable (config.py and drive_report.py live there).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import common  # noqa: E402
import config  # noqa: E402

st.set_page_config(page_title=common.APP_TITLE, page_icon=":material/hard_drive:", layout="wide")

# Pages are listed here rather than found in pages/, so the menu shows these titles, not file names.
pages = [st.Page("pages/report.py", title=common.REPORT_PAGE_TITLE, icon=":material/description:", default=True),
         st.Page("pages/ask.py", title=common.ASK_PAGE_TITLE, icon=":material/forum:")]
current_page = st.navigation(pages)

# The sidebar is drawn before the page runs, and explains how the open page's content is made.
common.show_sidebar(common.loaded_quarters(config.BUCKET, config.MANIFEST_PREFIX),
                    common.glossary_rows(config.SMART_CSV), current_page.title)
current_page.run()
