"""Streamlit page: ask a question about Drive Stats in plain English.

The page is only the user interface (Question Input and Results View). The
pipeline is in code/scripts/ask_drivestats.py and the clients come from
build_ask_dependencies() in code/scripts/ask_factory.py.

streamlit_app.py opens this page, so run the app as usual:
    streamlit run code/app/streamlit_app.py
"""
import sys
from pathlib import Path

import streamlit as st  # builds a web page from a Python script

# Make code/scripts (ask_drivestats.py, ask_factory.py) and code/app (common.py) importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import common  # noqa: E402
from ask_drivestats import answer_user_question  # noqa: E402
from ask_factory import build_ask_dependencies  # noqa: E402
from ask_types import AskStatus  # noqa: E402

EXAMPLE_QUESTIONS = [
    "Which drive models had the highest failure rate in 2025Q1?",
    "How many drives failed each month in 2025Q1?",
    "How often was SMART 5 non-zero on the day a drive failed?",
]

# Badge shown above each result: (label, colour, icon).
STATUS_BADGES = {
    AskStatus.OK: ("Answered", "green", ":material/check_circle:"),
    AskStatus.NO_SQL: ("Not in the data", "gray", ":material/block:"),
    AskStatus.NO_DATA: ("Months not loaded", "blue", ":material/event_busy:"),
    AskStatus.REJECTED: ("Query rejected", "orange", ":material/shield:"),
    AskStatus.STOPPED: ("Stopped at 1 GB", "orange", ":material/front_hand:"),
    AskStatus.FAILED: ("Query failed", "red", ":material/error:"),
}


@st.cache_resource
def load_dependencies():
    """Create the clients and the Schema Context once, not on every click."""
    return build_ask_dependencies()


def use_example():
    """Copy the clicked example into the question box, then clear the pill so it can be clicked again."""
    st.session_state["question"] = st.session_state["example"]
    st.session_state["example"] = None


def show_sql(ask_result):
    """The SQL query and the assumption the SQL Writer made, if any."""
    st.code(ask_result["sql_query"], language="sql")
    if ask_result["sql_assumption"]:
        st.caption(f"Assumption: {ask_result['sql_assumption']}")


def show_result(ask_result, max_result_rows):
    """Results View: a status badge and the answer or reason, then the table and SQL query, then the cost."""
    status = ask_result["status"]
    with st.container(border=True):
        label, colour, icon = STATUS_BADGES[status]
        st.badge(label, icon=icon, color=colour)
        if status == AskStatus.OK:
            st.markdown(ask_result["answer_text"])
            st.caption(ask_result["query_explanation"])
        elif status == AskStatus.NO_SQL:
            st.info(f"The drive data cannot answer this question. {ask_result['failure_reason']}")
        elif status == AskStatus.NO_DATA:
            st.info(ask_result["answer_text"])
        elif status == AskStatus.REJECTED:
            st.warning(f"The query was not run, because the SQL validator rejected it: {ask_result['failure_reason']}")
        elif status == AskStatus.STOPPED:
            st.warning(f"Athena stopped the query at the 1 GB scan cap: {ask_result['failure_reason']}")
        else:
            st.error(f"Athena could not run the query: {ask_result['failure_reason']}")

    # The table is shown only for answers, because a no_data table of zeros would look like a real answer.
    if status == AskStatus.OK:
        table_tab, sql_tab = st.tabs([":material/table: **Result table**", ":material/code: **SQL query**"])
        with table_tab:
            st.dataframe(ask_result["result_rows"], width="stretch")
            if len(ask_result["result_rows"]) == max_result_rows:
                st.caption(f"Only the first {max_result_rows} rows are shown and were given to the model.")
        with sql_tab:
            show_sql(ask_result)
    elif ask_result["sql_query"]:
        with st.expander("SQL query"):
            show_sql(ask_result)

    with st.expander(":material/payments: Query Cost"):
        common.show_cost_table(ask_cost_rows(ask_result), ask_result["total_cost_usd"])


def ask_cost_rows(ask_result):
    """Query Cost rows for one question: (step, data scanned or tokens, cost), for the steps that ran."""
    rows = []
    if ask_result["sql_writer_input_tokens"] is not None:
        rows.append(("LLM call: SQL Writer",
                     common.format_tokens(ask_result["sql_writer_input_tokens"], ask_result["sql_writer_output_tokens"]),
                     ask_result["sql_writer_cost_usd"]))
    if ask_result["bytes_scanned"] is not None:
        rows.append(("Athena query", common.describe_scan(ask_result["bytes_scanned"]), ask_result["cost_usd"]))
    if ask_result["answer_writer_input_tokens"] is not None:
        rows.append(("LLM call: Answer Writer",
                     common.format_tokens(ask_result["answer_writer_input_tokens"],
                                          ask_result["answer_writer_output_tokens"]),
                     ask_result["answer_writer_cost_usd"]))
    return rows


st.title("Ask a question")
st.markdown("Ask about failures, failure rates, drive models or SMART attributes for the loaded quarters "
            "listed in the sidebar. Each question runs one small query, and its cost is under "
            "**Query Cost** below the answer.")

try:
    query_runner, llm_client, history_store, schema_context, max_result_rows = load_dependencies()
except ValueError as error:  # a required setting is missing in .env
    st.error(str(error))
    st.stop()

st.pills(":material/lightbulb: **Try an example:** click one to fill in the question box",
         EXAMPLE_QUESTIONS, key="example", on_change=use_example)

with st.form("ask_form"):
    user_question = st.text_area("Question", key="question", placeholder="How many drives failed in March 2025?")
    submitted = st.form_submit_button("Ask", type="primary", icon=":material/send:")
st.caption(":gray[This page cannot answer questions about drive prices, why a drive failed, "
           "or months that are not loaded.]")

if submitted:
    if not user_question.strip():
        st.warning("Type a question first.")
    else:
        with st.spinner("Writing the query, running it in Athena and writing the answer..."):
            ask_result = answer_user_question(query_runner, llm_client, user_question.strip(),
                                              schema_context, max_result_rows)
        # The result is kept in the session, so opening the SQL expander does not ask again.
        st.session_state["ask_result"] = ask_result
        try:
            history_store.save_query_record(ask_result)
        except Exception as error:  # the answer is still shown if the record cannot be saved
            # Only the error type is shown, because S3 error messages can contain the bucket name.
            st.warning(f"The Query History record could not be saved to S3 ({type(error).__name__}).")

if "ask_result" in st.session_state:
    show_result(st.session_state["ask_result"], max_result_rows)
