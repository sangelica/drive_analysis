"""Tests for the question page, run with Streamlit's test runner and fake adapters.

build_ask_dependencies is replaced before the page runs, so no AWS or LLM service is called.
"""
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest  # runs a Streamlit script without a browser

import ask_factory
from adapters import S3QueryHistoryStore
from ask_drivestats import NO_DATA_ANSWER
from ask_types import AthenaQueryResult
from test_adapters import DummyS3
from test_answer_user_question import ANSWER_REPLY, ROWS, VALID_SQL_REPLY, FakeLlmClient, FakeQueryRunner

PAGE = str(Path(__file__).resolve().parents[1] / "app" / "pages" / "ask.py")
# Bold labels with icons, so the tabs read as clickable.
TAB_LABELS = [":material/table: **Result table**", ":material/code: **SQL query**"]


@pytest.fixture
def run_page(monkeypatch):
    """Run the page with the given fakes, then ask one question; returns the AppTest and the S3 dummy."""
    def run(llm, runner, question="Which month had the most failures?"):
        s3 = DummyS3()
        store = S3QueryHistoryStore(s3, "test-bucket", "asks/drivestats/")
        monkeypatch.setattr(ask_factory, "build_ask_dependencies",
                            lambda: (runner, llm, store, "SCHEMA TEXT", 50))
        st.cache_resource.clear()  # load_dependencies is cached across runs
        app = AppTest.from_file(PAGE).run()
        app.text_area[0].input(question)
        app.button[0].click().run()
        return app, s3
    return run


def test_shows_the_answer_sql_table_and_cost(run_page):
    app, s3 = run_page(FakeLlmClient(VALID_SQL_REPLY, ANSWER_REPLY), FakeQueryRunner(rows=ROWS))

    assert not app.exception
    assert any("March 2025 had the most failures, with 400." in element.value for element in app.markdown)
    assert "db_smart_logs.drivestats" in app.code[0].value
    assert len(app.dataframe) == 1
    assert [tab.label for tab in app.tabs] == TAB_LABELS


def cost_table(app):
    """The Query Cost table as a DataFrame."""
    return app.expander[-1].table[0].value


def test_the_cost_is_in_a_query_cost_section_at_the_bottom(run_page):
    app, _s3 = run_page(FakeLlmClient(VALID_SQL_REPLY, ANSWER_REPLY), FakeQueryRunner(rows=ROWS))

    assert "Query Cost" in app.expander[-1].label
    assert "$" not in app.markdown[0].value  # the instruction line points to the section instead


def test_the_cost_breakdown_lists_each_step_and_the_total(run_page):
    # Each fake LLM call uses 1,000 + 200 tokens and costs $0.0002; the fake query costs $0.00005.
    app, _s3 = run_page(FakeLlmClient(VALID_SQL_REPLY, ANSWER_REPLY), FakeQueryRunner(rows=ROWS))

    table = cost_table(app)
    assert list(table["Step"]) == ["LLM call: SQL Writer", "Athena query", "LLM call: Answer Writer", "Total"]
    assert list(table["Data scanned or tokens"]) == ["1,000 in · 200 out", "82 bytes, billed as 10 MB",
                                                     "1,000 in · 200 out", ""]
    assert list(table["Cost"]) == ["$0.000200", "$0.000050", "$0.000200", "$0.000450"]


def test_no_sql_costs_only_the_sql_writer(run_page):
    app, _s3 = run_page(FakeLlmClient("<no_sql>The data has no drive prices.</no_sql>"), FakeQueryRunner(rows=ROWS),
                        question="What does a 16 TB drive cost?")

    assert list(cost_table(app)["Step"]) == ["LLM call: SQL Writer", "Total"]


def test_an_answer_gets_a_green_badge(run_page):
    app, s3 = run_page(FakeLlmClient(VALID_SQL_REPLY, ANSWER_REPLY), FakeQueryRunner(rows=ROWS))

    assert any(":green-badge" in element.value and "Answered" in element.value for element in app.markdown)


def test_an_example_question_fills_the_question_box(monkeypatch):
    monkeypatch.setattr(ask_factory, "build_ask_dependencies",
                        lambda: (FakeQueryRunner(rows=ROWS), FakeLlmClient(), None, "SCHEMA TEXT", 50))
    st.cache_resource.clear()
    app = AppTest.from_file(PAGE).run()

    example = app.pills[0].options[0]
    app.pills[0].set_value(example).run()

    assert app.text_area[0].value == example
    assert ":material/lightbulb:" in app.pills[0].label  # the label invites a click


def test_a_larger_scan_shows_the_exact_cost(run_page):
    class LargeScanRunner(FakeQueryRunner):
        def run_query(self, sql_query):
            self.queries.append(sql_query)
            return AthenaQueryResult(result_rows=self.rows, bytes_scanned=52_428_800, cost_usd=0.000238)

    app, s3 = run_page(FakeLlmClient(VALID_SQL_REPLY, ANSWER_REPLY), LargeScanRunner(rows=ROWS))

    athena_row = cost_table(app).iloc[1]
    assert athena_row["Data scanned or tokens"] == "50.0 MB"
    assert athena_row["Cost"] == "$0.000238"


def test_no_data_shows_the_message_and_cost_but_no_table(run_page):
    llm = FakeLlmClient(VALID_SQL_REPLY)
    runner = FakeQueryRunner(rows=[{"failures": 0}], bytes_scanned=0)

    app, s3 = run_page(llm, runner, question="How many drives failed in March 2024?")

    assert NO_DATA_ANSWER in app.info[0].value
    assert len(app.dataframe) == 0  # a table of zeros would look like a real answer
    assert len(app.tabs) == 0
    assert cost_table(app).iloc[1]["Data scanned or tokens"] == "0 bytes, billed as 10 MB at most"
    assert '"status": "no_data"' in s3.put_calls[0]["Body"].decode("utf-8")


def test_saves_one_query_history_record(run_page):
    app, s3 = run_page(FakeLlmClient(VALID_SQL_REPLY, ANSWER_REPLY), FakeQueryRunner(rows=ROWS))

    assert len(s3.put_calls) == 1
    assert s3.put_calls[0]["Key"].startswith("asks/drivestats/")


def test_shows_the_reason_when_no_query_was_written(run_page):
    llm = FakeLlmClient("<no_sql>The data has no drive prices.</no_sql>")
    runner = FakeQueryRunner(rows=ROWS)

    app, s3 = run_page(llm, runner, question="What does a 16 TB drive cost?")

    assert len(app.info) == 1
    assert runner.queries == []  # nothing was sent to Athena
    assert len(app.dataframe) == 0
    assert len(s3.put_calls) == 1  # no_sql runs are recorded too


def test_asks_for_a_question_when_the_box_is_empty(run_page):
    runner = FakeQueryRunner(rows=ROWS)

    app, s3 = run_page(FakeLlmClient(), runner, question="   ")

    assert len(app.warning) == 1
    assert runner.queries == []
    assert s3.put_calls == []


def test_shows_an_error_when_a_setting_is_missing(monkeypatch):
    def missing_settings():
        raise ValueError("Set ASK_AWS_PROFILE in .env before starting the question page.")

    monkeypatch.setattr(ask_factory, "build_ask_dependencies", missing_settings)
    st.cache_resource.clear()

    app = AppTest.from_file(PAGE).run()

    assert "ASK_AWS_PROFILE" in app.error[0].value
    assert len(app.text_area) == 0  # the page stops before the question box
