"""Streamlit page: the saved reliability report for one quarter, with its headline numbers.

The page is only the user interface. Every Athena, model and S3 call is in
code/scripts/drive_report.py, so the same logic can move to a Lambda later.

streamlit_app.py opens this page, so run the app as usual:
    streamlit run code/app/streamlit_app.py
"""
import sys
from pathlib import Path

import anthropic  # Anthropic's client for the Claude API
import boto3
import streamlit as st  # builds a web page from a Python script

# Make code/scripts (config.py, drive_report.py) and code/app (common.py) importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import common  # noqa: E402
import config  # noqa: E402
import drive_report  # noqa: E402


def show_headline(totals):
    """Four tiles with the quarter's totals, from the facts the report was written from."""
    tiles = [(":blue[Drive-days]", f"{totals['drive_days']:,}", ":material/hard_drive:"),
             (":blue[Average drives per day]", f"{totals['avg_drives_per_day']:,}", ":material/storage:"),
             (":red[Failures]", f"{totals['failures']:,}", ":material/heart_broken:"),
             (":orange[Annualised failure rate]", f"{totals['afr_pct']:.2f}%", ":material/trending_down:")]
    for column, (label, value, icon) in zip(st.columns(len(tiles)), tiles):
        column.metric(label, value, border=True, icon=icon)


st.title("Quarterly Drive Reliability Report")
st.markdown("Pick a quarter to read its saved report. **Regenerate report** writes a new one "
            "from the latest data. Its cost is under **Query Cost** at the bottom of the page.")

s3 = boto3.client("s3")

# Only quarters whose Glue run finished (they have a done-marker) can be reported on.
quarters = common.loaded_quarters(config.BUCKET, config.MANIFEST_PREFIX)
if not quarters:
    st.warning("No quarters have been loaded yet.")
    st.stop()

picker_column, button_column = st.columns([3, 1], vertical_alignment="bottom")
quarter = picker_column.selectbox("Quarter", quarters, format_func=common.describe_quarter)
saved = drive_report.load_report(s3, config.BUCKET, config.REPORT_PREFIX, quarter)
button_label = "Generate report" if saved is None else "Regenerate report"

if button_column.button(button_label, icon=":material/refresh:", type="primary", width="stretch"):
    if not config.MODEL_ID:
        st.error(f"{config.MODEL_ID_SETTING} is not set in .env.")
        st.stop()
    athena = boto3.client("athena")
    if config.LLM_PROVIDER == "anthropic":
        llm = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY, which config loaded from .env
    else:
        llm = boto3.client("bedrock-runtime", region_name=config.BEDROCK_REGION)
    with st.spinner("Running Athena queries and asking the model..."):
        report, facts, run_cost = drive_report.make_report(
            athena, llm, quarter, config.SQL_DIR, config.SMART_CSV, config.MODEL_ID,
            config.ATHENA_WORKGROUP, config.ATHENA_OUTPUT, config.LLM_PROVIDER,
            config.ATHENA_PRICE_PER_TB, config.LLM_INPUT_PRICE_PER_MTOK, config.LLM_OUTPUT_PRICE_PER_MTOK,
        )
        drive_report.save_report(s3, config.BUCKET, config.REPORT_PREFIX, quarter, report, facts, run_cost)
    saved = (report, facts, run_cost)

if saved is None:
    st.info(f"No report has been saved for {quarter} yet. Select **Generate report** to write one.")
    st.stop()

report, facts, run_cost = saved
if facts.get("totals"):
    show_headline(facts["totals"][0])
with st.container(border=True):
    st.markdown(report)
with st.expander(":material/fact_check: Facts behind this report"):
    st.json(facts)
with st.expander(":material/payments: Query Cost"):
    st.markdown("Reading a saved report costs nothing. These are the costs of the run that wrote it.")
    if run_cost is None:
        st.info("This report was saved before costs were recorded. Regenerate it to see what a run costs.")
    else:
        common.show_cost_table(common.report_cost_rows(run_cost), run_cost["total_cost_usd"])

# Leads readers from the report to the question page, for anything the report does not cover.
st.markdown("**Want to know something the report does not cover?**")
if st.button("Ask your own question", icon=":material/forum:", type="primary"):
    st.switch_page("pages/ask.py")
