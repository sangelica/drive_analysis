"""Streamlit app: shows the Bedrock-written analysis report for a quarter of Drive Stats.

The app is only the user interface. Every Athena, model and S3 call is in
code/scripts/drive_report.py, so the same logic can move to a Lambda later.

Run from the project root, with the provider's model ID set in .env:
    streamlit run code/app/streamlit_app.py
"""
import sys
from pathlib import Path

import anthropic  # Anthropic's client for the Claude API
import boto3
import streamlit as st  # builds a web page from a Python script

# Make code/scripts importable (config.py and drive_report.py live there).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import config  # noqa: E402
import drive_report  # noqa: E402

st.set_page_config(page_title="Drive reliability report", layout="wide")
st.title("Drive reliability report")
st.caption(
    "Backblaze Drive Stats. Athena computes every number, and a Claude model writes the text "
    "from those numbers only."
)

s3 = boto3.client("s3")

# Only quarters whose Glue run finished (they have a done-marker) can be reported on.
quarters = drive_report.list_quarters(s3, config.BUCKET, config.MANIFEST_PREFIX)
if not quarters:
    st.warning("No quarters have been loaded yet.")
    st.stop()

quarter = st.selectbox("Quarter", quarters)
saved = drive_report.load_report(s3, config.BUCKET, config.REPORT_PREFIX, quarter)

if saved is None:
    st.info(f"No report has been saved for {quarter} yet.")
    button_label = "Generate report"
else:
    button_label = "Regenerate report"

if st.button(button_label):
    if not config.MODEL_ID:
        st.error(f"{config.MODEL_ID_SETTING} is not set in .env.")
        st.stop()
    athena = boto3.client("athena")
    if config.LLM_PROVIDER == "anthropic":
        llm = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY, which config loaded from .env
    else:
        llm = boto3.client("bedrock-runtime", region_name=config.BEDROCK_REGION)
    with st.spinner("Running Athena queries and asking the model..."):
        report, facts = drive_report.make_report(
            athena, llm, quarter, config.SQL_DIR, config.SMART_CSV, config.MODEL_ID,
            config.ATHENA_WORKGROUP, config.ATHENA_OUTPUT, config.LLM_PROVIDER,
        )
        drive_report.save_report(s3, config.BUCKET, config.REPORT_PREFIX, quarter, report, facts)
    saved = (report, facts)

if saved is not None:
    report, facts = saved
    st.markdown(report)
    with st.expander("Facts the report was written from (Athena results)"):
        st.json(facts)
