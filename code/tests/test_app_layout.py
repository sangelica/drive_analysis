"""Tests for the app's router, shared sidebar and report page, run with Streamlit's test runner.

A fake config module replaces config.py, and the S3 helpers in drive_report are replaced,
so no .env setting, AWS service or LLM is used.
"""
import sys
from pathlib import Path
from types import SimpleNamespace  # a plain object with attributes, standing in for config.py

import boto3
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest  # runs a Streamlit script without a browser

import drive_report

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))  # makes common.py importable

import common  # noqa: E402

ROUTER = str(APP_DIR / "streamlit_app.py")
REPORT_PAGE = str(APP_DIR / "pages" / "report.py")

FACTS = {"quarter": "2025Q1",
         "totals": [{"drive_days": 27799986, "days": 90, "avg_drives_per_day": 308889,
                     "failures": 1067, "afr_pct": 1.4}]}
# Made-up costs in the form make_report() returns them.
RUN_COST = {"athena_queries": [{"name": "totals", "bytes_scanned": 82, "cost_usd": 0.0000477},
                               {"name": "smart_signals", "bytes_scanned": 41 * 1024 ** 2, "cost_usd": 0.0001955}],
            "llm_call": {"input_tokens": 9800, "output_tokens": 650, "cost_usd": 0.001305},
            "total_cost_usd": 0.0015482}


@pytest.fixture
def fake_settings(monkeypatch, smart_csv):
    """Replace config, S3 and the saved report, so the pages run without AWS."""
    fake_config = SimpleNamespace(BUCKET="test-bucket", MANIFEST_PREFIX="_manifests/drivestats/",
                                  REPORT_PREFIX="reports/drivestats/", SMART_CSV=smart_csv)
    monkeypatch.setitem(sys.modules, "config", fake_config)
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: object())
    monkeypatch.setattr(drive_report, "list_quarters", lambda s3, bucket, prefix: ["2025Q1"])
    monkeypatch.setattr(drive_report, "load_report",
                        lambda s3, bucket, prefix, quarter: ("# Drive Reliability Report: 2025Q1", FACTS, RUN_COST))
    st.cache_data.clear()  # loaded_quarters and glossary_rows are cached across runs


def test_describe_quarter_names_the_months():
    assert common.describe_quarter("2025Q1") == "2025Q1 · Jan–Mar 2025"
    assert common.describe_quarter("2024Q4") == "2024Q4 · Oct–Dec 2024"


def test_failure_indicators_are_the_five_backblaze_attributes(smart_csv):
    rows = drive_report.read_glossary_rows(smart_csv)

    names = [row["name"] for row in common.failure_indicators(rows)]

    assert names == ["Reallocated Sectors Count", "Reported Uncorrectable Errors", "Command Timeout",
                     "Current Pending Sector Count", "Offline Uncorrectable Sector Count"]


def test_search_glossary_matches_id_name_or_meaning(smart_csv):
    rows = drive_report.read_glossary_rows(smart_csv)

    assert [row["smart_id"] for row in common.search_glossary(rows, "194")] == ["194"]
    assert len(common.search_glossary(rows, "TIMEOUT")) >= 1
    assert len(common.search_glossary(rows, "")) == 93


def test_router_shows_the_sidebar_and_opens_the_report_page(fake_settings):
    app = AppTest.from_file(ROUTER).run()

    assert not app.exception
    sidebar_text = " ".join(element.value for element in app.sidebar.markdown)
    assert common.APP_TITLE in sidebar_text
    assert "Jan–Mar 2025" in sidebar_text
    assert "Reallocated Sectors Count" in sidebar_text
    assert "Offline Uncorrectable Sector Count" in sidebar_text
    assert app.title[0].value == "Quarterly Drive Reliability Report"  # the default page


def test_sidebar_subtitle_explains_the_data_and_smart(fake_settings):
    app = AppTest.from_file(ROUTER).run()

    subtitle = app.sidebar.caption[0].value
    assert "Backblaze's data centers" in subtitle
    assert "Self-Monitoring, Analysis and Reporting Technology" in subtitle
    assert "one record per drive per day" not in subtitle


def test_sidebar_credits_backblaze_as_the_data_source(fake_settings):
    app = AppTest.from_file(ROUTER).run()

    credit = app.sidebar.caption[-1].value
    assert "Backblaze Drive Stats" in credit
    assert "https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data" in credit
    assert "not sold" in credit


def flow_text(app):
    """Text of the first sidebar expander, which explains how the open page's content is made."""
    return " ".join(element.value for element in app.sidebar.expander[0].markdown)


def test_sidebar_explains_how_the_report_is_generated_on_the_report_page(fake_settings):
    app = AppTest.from_file(ROUTER).run()

    flow = app.sidebar.expander[0]
    assert "How this report is generated" in flow.label
    assert flow.proto.expanded
    assert [heading.value for heading in app.sidebar.subheader] == ["Data loaded", "Key terms"]
    assert "fixed set of SQL queries" in flow_text(app)
    assert ":green[:material/database:]" in flow_text(app)  # an icon, not a number, starts each step
    assert "1. " not in flow_text(app)
    assert "never from the model" in flow_text(app)
    assert "read-only SQL query" not in flow_text(app)


def draw_sidebar(page_title):
    """Draw only the sidebar, as the router does for the given page."""
    import common
    common.show_sidebar(["2025Q1"], [], page_title)


def test_sidebar_explains_how_answers_are_generated_on_the_question_page():
    # The test runner's switch_page runs a page without the router, so the sidebar is drawn on its own here.
    app = AppTest.from_function(draw_sidebar, args=(common.ASK_PAGE_TITLE,)).run()

    assert not app.exception
    assert "How answers are generated" in app.sidebar.expander[0].label
    assert "read-only SQL query" in flow_text(app)
    assert "fixed set of SQL queries" not in flow_text(app)


def test_report_page_shows_the_headline_numbers(fake_settings):
    app = AppTest.from_file(REPORT_PAGE).run()

    assert not app.exception
    values = [metric.value for metric in app.metric]
    assert values == ["27,799,986", "308,889", "1,067", "1.40%"]
    assert app.button[0].label == "Regenerate report"
    assert app.button[0].proto.type == "primary"  # a filled button, so it reads as clickable


def test_report_page_puts_the_cost_in_a_query_cost_section_after_the_facts(fake_settings):
    app = AppTest.from_file(REPORT_PAGE).run()

    labels = [expander.label for expander in app.expander]
    assert labels[0] == ":material/fact_check: Facts behind this report"
    assert "Query Cost" in labels[1]
    cost_text = " ".join(element.value for element in app.expander[1].markdown)
    assert "Reading a saved report costs nothing." in cost_text
    assert "$" not in app.markdown[0].value  # the instruction line points to the section instead


def test_report_query_cost_shows_each_step_and_the_total(fake_settings):
    app = AppTest.from_file(REPORT_PAGE).run()

    table = app.expander[1].table[0].value
    assert list(table["Step"]) == ["Athena: totals", "Athena: SMART signals on failure days",
                                   "LLM call: report text", "Total"]
    assert list(table["Data scanned or tokens"]) == ["82 bytes, billed as 10 MB", "41.0 MB",
                                                     "9,800 in · 650 out", ""]
    assert list(table["Cost"]) == ["$0.000048", "$0.000196", "$0.001305", "$0.001548"]
    notes = " ".join(caption.value for caption in app.expander[1].caption)
    assert "billed for at least 10 MB" in notes  # Athena's starting cost
    assert "no starting cost" in notes            # the LLM has none


def test_report_saved_before_costs_were_recorded_asks_for_a_regenerate(fake_settings, monkeypatch):
    monkeypatch.setattr(drive_report, "load_report", lambda s3, bucket, prefix, quarter: ("# R", FACTS, None))

    app = AppTest.from_file(REPORT_PAGE).run()

    assert "Regenerate it to see what a run costs." in app.expander[1].info[0].value
    assert len(app.expander[1].table) == 0


def test_cost_formats():
    assert common.format_bytes(82) == "82 bytes"
    assert common.format_bytes(41 * 1024 ** 2) == "41.0 MB"
    assert common.format_bytes(3 * 1024 ** 3) == "3.00 GB"
    assert common.describe_scan(0) == "0 bytes, billed as 10 MB at most"  # AWS does not say if 0 bytes is billed
    assert common.describe_scan(82) == "82 bytes, billed as 10 MB"
    assert common.format_cost(0.0000477) == "$0.000048"
    assert common.format_cost(None) == "price not set"


def test_report_page_links_to_the_question_page(fake_settings):
    app = AppTest.from_file(REPORT_PAGE).run()

    assert "Ask your own question" in [button.label for button in app.button]
