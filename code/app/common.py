"""UI pieces that both pages share: the sidebar, the SMART glossary dialog and the list of loaded quarters.

Only display code is here. The pages pass in the settings, and the data comes from
code/scripts/drive_report.py.
"""
import boto3
import streamlit as st  # builds a web page from a Python script

import drive_report

APP_TITLE = "Drive Reliability Explorer"
REPORT_PAGE_TITLE = "Quarterly report"
ASK_PAGE_TITLE = "Ask a question"

# Sidebar explanation of how the open page's content is made: page title -> (expander label, steps).
# Each step starts with an icon for what it works on, e.g. the database for an Athena query.
FLOW_STEPS = {
    REPORT_PAGE_TITLE: ("How this report is generated", [
        (":material/database:", "A fixed set of SQL queries runs in Athena for the chosen quarter: totals, "
                                "failure rates by drive model and by month, and SMART signals on failure days."),
        (":material/calculate:", "Every number comes from Athena, never from the model."),
        (":material/edit_note:", "The model writes the report from those numbers and the SMART attribute "
                                 "meanings only."),
        (":material/save:", "The report is saved, so reading it again costs nothing until you regenerate it."),
    ]),
    ASK_PAGE_TITLE: ("How answers are generated", [
        (":material/code:", "The model turns your question into a read-only SQL query."),
        (":material/verified_user:", "The query is checked, then Athena runs it on the drive data and stops it "
                                     "at 1 GB scanned."),
        (":material/calculate:", "Every number comes from Athena, never from the model."),
        (":material/edit_note:", "The model writes the answer from those numbers only."),
        (":material/history:", "The question, the query and the answer are saved to the Query History."),
    ]),
}
# Backblaze's terms ask users of the data to cite Backblaze as the source and not to sell the data.
DATA_CREDIT = ("Data: [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data), "
               "© Backblaze. Used under Backblaze's terms: the source is cited and the data is not sold.")
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# Short meanings for the sidebar. The model gets the longer DEFINITIONS in drive_report.py.
KEY_TERMS = [
    ("Drive-day", "One drive running for one day. More drives or more days give more drive-days."),
    ("Failures", "Drives that stopped working. A drive fails at most once."),
    ("AFR", "Annualised failure rate: the share of drives that fail in one year at this rate. "
            "An AFR of 1.4% means about 1.4 of every 100 drives fail per year."),
]


# Names of the report's queries in the Query Cost table, e.g. 'by_model' -> 'Athena: failures by model'.
QUERY_LABELS = {"totals": "totals", "by_model": "failures by model", "by_month": "failures by month",
                "smart_signals": "SMART signals on failure days"}

PRICING_NOTE = ("Athena starting cost: each query is billed for at least 10 MB, even when it scans less. "
                "Above 10 MB, a query is billed by the data it scans, rounded up to the next MB. "
                "LLM calls have no starting cost: they are billed by tokens, and the model's hidden "
                "thinking counts as output tokens.")


def format_bytes(byte_count):
    """Bytes in a readable unit, e.g. 82 -> '82 bytes', 42991616 -> '41.0 MB'."""
    if byte_count < drive_report.BYTES_PER_MB:
        return f"{byte_count:,} bytes"
    if byte_count < 1024 * drive_report.BYTES_PER_MB:
        return f"{byte_count / drive_report.BYTES_PER_MB:.1f} MB"
    return f"{byte_count / (1024 * drive_report.BYTES_PER_MB):.2f} GB"


def describe_scan(bytes_scanned):
    """What Athena scanned and, under 10 MB, what it bills, e.g. '82 bytes, billed as 10 MB'."""
    if bytes_scanned == 0:
        # AWS does not say whether a 0-byte scan is billed, so the minimum is an upper bound.
        return "0 bytes, billed as 10 MB at most"
    if bytes_scanned < drive_report.MIN_BILLED_BYTES:
        return f"{format_bytes(bytes_scanned)}, billed as 10 MB"
    return format_bytes(bytes_scanned)


def format_tokens(input_tokens, output_tokens):
    """Tokens of one LLM call, e.g. '9,800 in · 650 out'."""
    return f"{input_tokens:,} in · {output_tokens:,} out"


def format_cost(cost_usd):
    """A cost to six decimals, e.g. 0.0000477 -> '$0.000048'. None means a price is not set."""
    if cost_usd is None:
        return "price not set"
    return f"${cost_usd:.6f}"


def report_cost_rows(run_cost):
    """Query Cost rows for a report run: (step, data scanned or tokens, cost), one per Athena query, then the LLM."""
    rows = [(f"Athena: {QUERY_LABELS.get(query['name'], query['name'])}",
             describe_scan(query["bytes_scanned"]), query["cost_usd"])
            for query in run_cost["athena_queries"]]
    llm_call = run_cost["llm_call"]
    rows.append(("LLM call: report text", format_tokens(llm_call["input_tokens"], llm_call["output_tokens"]),
                 llm_call["cost_usd"]))
    return rows


def show_cost_table(cost_rows, total_cost_usd):
    """Query Cost table: one row per step and a total, then how Athena and the LLM are billed."""
    table = [{"Step": step, "Data scanned or tokens": usage, "Cost": format_cost(cost_usd)}
             for step, usage, cost_usd in cost_rows]
    table.append({"Step": "Total", "Data scanned or tokens": "", "Cost": format_cost(total_cost_usd)})
    st.table(table)
    st.caption(PRICING_NOTE)
    if any(cost_usd is None for step, usage, cost_usd in cost_rows):
        st.caption("Set LLM_INPUT_PRICE_PER_MTOK and LLM_OUTPUT_PRICE_PER_MTOK in .env to see the LLM costs.")


@st.cache_data(ttl=300)
def loaded_quarters(bucket, manifest_prefix):
    """Quarters with a done-marker, newest first. Cached for 5 minutes, so each click does not list S3 again."""
    return drive_report.list_quarters(boto3.client("s3"), bucket, manifest_prefix)


@st.cache_data
def glossary_rows(smart_csv):
    """Rows of docs/smart_attributes.csv, read once per server."""
    return drive_report.read_glossary_rows(smart_csv)


def describe_quarter(quarter):
    """Name a quarter with its months, e.g. '2025Q1' -> '2025Q1 · Jan–Mar 2025'."""
    year, first_month, last_month = drive_report.quarter_range(quarter)
    return f"{quarter} · {MONTH_NAMES[first_month - 1]}–{MONTH_NAMES[last_month - 1]} {year}"


def failure_indicators(rows):
    """The SMART attributes that Backblaze found most often before a failure (5, 187, 188, 197, 198)."""
    return [row for row in rows if row["backblaze_failure_indicator"] == "yes"]


def search_glossary(rows, search_text):
    """Rows whose ID, name or meaning contains the search text, ignoring case. Empty text keeps every row."""
    search_text = search_text.strip().lower()
    if not search_text:
        return rows
    return [row for row in rows
            if search_text == row["smart_id"]
            or search_text in row["name"].lower()
            or search_text in row["meaning"].lower()]


@st.dialog("All SMART attributes", width="large")
def show_glossary(rows):
    """Searchable table of every SMART attribute, opened from the sidebar."""
    search_text = st.text_input("Search by ID, name or meaning", placeholder="e.g. 194 or temperature")
    table = [{"ID": int(row["smart_id"]),
              "Name": row["name"] or "Vendor-specific",
              "Lower or higher is better": row["better"],
              "Critical": row["critical"] == "yes",
              "Failure indicator": row["backblaze_failure_indicator"] == "yes",
              "Meaning": row["meaning"]}
             for row in search_glossary(rows, search_text)]
    st.dataframe(table, hide_index=True, width="stretch")


def show_sidebar(quarters, rows, page_title):
    """Sidebar shown on every page: the loaded data, how the open page's content is made, key terms and SMART attributes.

    Args:
        quarters: Loaded quarters, e.g. ['2025Q1'].
        rows: Rows from glossary_rows().
        page_title: Title of the open page, REPORT_PAGE_TITLE or ASK_PAGE_TITLE.
    """
    with st.sidebar:
        st.markdown(f"### :blue[{APP_TITLE}]")
        st.caption("How often the drives in Backblaze's data centers fail, by drive model and by month. "
                   "SMART (Self-Monitoring, Analysis and Reporting Technology) is the health data each drive "
                   "reports about itself every day, such as how many bad sectors it has found. "
                   "The explorer shows which SMART warning signs appear before a drive fails.")

        st.subheader("Data loaded", divider="blue")
        if quarters:
            for quarter in sorted(quarters):
                st.markdown(f":blue-badge[:material/calendar_month: {describe_quarter(quarter)}]")
        else:
            st.markdown("No quarters are loaded yet.")

        flow_label, flow_steps = FLOW_STEPS[page_title]
        with st.expander(f":green[:material/account_tree:] {flow_label}", expanded=True):
            for icon, step in flow_steps:
                st.markdown(f":green[{icon}] {step}")

        st.subheader("Key terms", divider="violet")
        for term, meaning in KEY_TERMS:
            st.markdown(f":violet[**{term}**]: {meaning}")

        with st.expander(":orange[:material/memory:] SMART attributes"):
            st.markdown("SMART is the self-check data each drive reports every day. "
                        "These five most often show up before a failure:")
            for row in failure_indicators(rows):
                st.markdown(f":orange[**SMART {row['smart_id']} · {row['name']}**]  \n{row['meaning']}")
            st.caption("For all five, lower is better.")
            if st.button(f"See all {len(rows)} attributes", icon=":material/menu_book:"):
                show_glossary(rows)

        st.divider()
        st.caption(f":material/source: {DATA_CREDIT}")
