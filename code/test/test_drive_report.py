"""Tests for drive_report.py, using fake AWS and Claude clients so no real calls are made."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace  # a plain object with attributes, like the anthropic library's replies

import pytest
from botocore.exceptions import ClientError

# Make code/scripts importable (drive_report.py lives there).
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import drive_report  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SQL_DIR = ROOT / "code" / "athena_sql"
SMART_CSV = ROOT / "docs" / "smart_attributes.csv"


def test_read_glossary_rows_returns_every_attribute():
    rows = drive_report.read_glossary_rows(SMART_CSV)

    assert len(rows) == 93
    assert rows[0]["smart_id"] == "1"
    indicators = [row["smart_id"] for row in rows if row["backblaze_failure_indicator"] == "yes"]
    assert indicators == ["5", "187", "188", "197", "198"]


class DummyAthenaClient:
    """Stands in for boto3's Athena client: one query that runs, then succeeds or fails."""

    def __init__(self, states, rows, bytes_scanned=3_000_000):
        self.states = list(states)  # states returned by get_query_execution, in order
        self.rows = rows            # result rows, header first, as lists of strings
        self.bytes_scanned = bytes_scanned
        self.started = []

    def start_query_execution(self, **params):
        self.started.append(params)
        return {"QueryExecutionId": "q1"}

    def get_query_execution(self, QueryExecutionId):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return {"QueryExecution": {"Status": {"State": state, "StateChangeReason": "bad SQL"},
                                   "Statistics": {"DataScannedInBytes": self.bytes_scanned}}}

    def get_paginator(self, name):
        rows = self.rows

        class Paginator:
            def paginate(self, QueryExecutionId):
                # One page; Athena's format: each cell is {'VarCharValue': text}
                data = [{"Data": [{"VarCharValue": v} for v in row]} for row in rows]
                return [{"ResultSet": {"Rows": data}}]

        return Paginator()


class DummyBedrockClient:
    """Stands in for boto3's bedrock-runtime client; records the request."""

    def __init__(self, text="# Report", stop_reason="end_turn"):
        self.text = text
        self.stop_reason = stop_reason
        self.requests = []

    def converse(self, **request):
        self.requests.append(request)
        return {
            "output": {"message": {"content": [{"text": self.text}]}},
            "stopReason": self.stop_reason,
            "usage": {"inputTokens": 5000, "outputTokens": 3000, "totalTokens": 8000},
        }


class DummyClaudeClient:
    """Stands in for anthropic.Anthropic(); records the request."""

    def __init__(self, text="# Report", stop_reason="end_turn"):
        self.requests = []
        reply = SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            stop_reason=stop_reason,
            usage=SimpleNamespace(input_tokens=5000, output_tokens=3000),
        )

        def create(**request):
            self.requests.append(request)
            return reply

        self.messages = SimpleNamespace(create=create)  # called as client.messages.create(...)


class DummyS3Client:
    """Stands in for boto3's S3 client, keeping objects in a dict."""

    def __init__(self, keys=None):
        self.objects = {}
        self.keys = keys or []

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")

        class Body:
            def __init__(self, data):
                self.data = data

            def read(self):
                return self.data

        return {"Body": Body(self.objects[Key])}

    def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": [{"Key": k} for k in self.keys]}


def test_definitions_keep_the_formula_and_add_plain_words():
    afr = drive_report.DEFINITIONS["afr_pct"]
    assert "failures / (drive_days / 365) x 100" in afr  # the SQL Writer still needs the formula
    assert "of every 100 drives fail per year" in afr     # the plain meaning for readers
    assert "drive-years" not in afr
    for meaning in drive_report.DEFINITIONS.values():
        assert "In plain words" in meaning


def test_quarter_range():
    assert drive_report.quarter_range("2025Q1") == (2025, 1, 3)
    assert drive_report.quarter_range("2024Q4") == (2024, 10, 12)


@pytest.mark.parametrize("bad", ["2025Q5", "2025-Q1", "25Q1", "2025Q", ""])
def test_quarter_range_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        drive_report.quarter_range(bad)


def test_load_queries_fills_placeholders():
    """Every query gets the quarter's partition filter and no placeholder is left."""
    queries = drive_report.load_queries("2025Q2", SQL_DIR)

    assert list(queries) == list(drive_report.QUERY_FILES)
    for name, sql in queries.items():
        assert "${" not in sql, name
        assert "year = 2025 AND month BETWEEN 4 AND 6" in sql, name
        assert "--" not in sql, name  # comment lines dropped
    assert f">= {drive_report.MIN_DRIVE_DAYS}" in queries["by_model"]


def test_convert_value():
    assert drive_report.convert_value("42") == 42
    assert drive_report.convert_value("1.5") == 1.5
    assert drive_report.convert_value("ST4000DM000") == "ST4000DM000"
    assert drive_report.convert_value(None) is None


def test_run_athena_returns_rows(monkeypatch):
    monkeypatch.setattr(drive_report.time, "sleep", lambda s: None)  # don't really wait
    athena = DummyAthenaClient(
        states=["RUNNING", "SUCCEEDED"],
        rows=[["month", "failures"], ["1", "310"], ["2", "290"]],
    )

    rows = drive_report.run_athena(athena, "SELECT 1", "primary", "s3://b/out/")

    assert rows == [{"month": 1, "failures": 310}, {"month": 2, "failures": 290}]
    assert athena.started[0]["ResultConfiguration"] == {"OutputLocation": "s3://b/out/"}


def test_run_athena_raises_on_failure(monkeypatch):
    monkeypatch.setattr(drive_report.time, "sleep", lambda s: None)
    athena = DummyAthenaClient(states=["FAILED"], rows=[])

    with pytest.raises(RuntimeError, match="bad SQL"):
        drive_report.run_athena(athena, "SELECT 1", "primary")


def test_prompt_has_facts_glossary_and_rules():
    """Bedrock gets every fact table, the SMART meanings and the 'use only these numbers' rule."""
    facts = {"quarter": "2025Q1", "min_drive_days": 50000, "totals": [{"failures": 999}],
             "by_model": [], "by_month": [], "smart_signals": []}
    glossary = drive_report.load_glossary(SMART_CSV, drive_report.REPORT_SMART_IDS)

    prompt = drive_report.build_prompt(facts, glossary)

    for name in ("totals", "by_model", "by_month", "smart_signals"):
        assert f'"{name}"' in prompt
    assert "999" in prompt
    assert "smart_5 (Reallocated Sectors Count)" in prompt
    assert glossary.count("\n") == len(drive_report.REPORT_SMART_IDS) - 1  # one line each
    assert "Use only numbers that appear in the facts" in drive_report.SYSTEM_RULES


def test_ask_bedrock_sends_rules_and_returns_text():
    bedrock = DummyBedrockClient(text="# Q1 report")

    text = drive_report.ask_bedrock(bedrock, "model-x", "RULES", "PROMPT")

    assert text == "# Q1 report"
    request = bedrock.requests[0]
    assert request["modelId"] == "model-x"
    assert request["system"] == [{"text": "RULES"}]
    assert request["messages"][0]["content"] == [{"text": "PROMPT"}]


def test_ask_bedrock_warns_when_cut_off(capsys):
    bedrock = DummyBedrockClient(stop_reason="max_tokens")
    drive_report.ask_bedrock(bedrock, "model-x", "RULES", "PROMPT")
    assert "may be cut off" in capsys.readouterr().out


def test_ask_claude_sends_rules_and_returns_text():
    claude = DummyClaudeClient(text="# Q1 report")

    text = drive_report.ask_claude(claude, "claude-x", "RULES", "PROMPT")

    assert text == "# Q1 report"
    request = claude.requests[0]
    assert request["model"] == "claude-x"
    assert request["system"] == "RULES"
    assert request["messages"] == [{"role": "user", "content": "PROMPT"}]


def test_ask_claude_warns_when_cut_off(capsys):
    claude = DummyClaudeClient(stop_reason="max_tokens")
    drive_report.ask_claude(claude, "claude-x", "RULES", "PROMPT")
    assert "may be cut off" in capsys.readouterr().out


def test_reply_limit_leaves_room_for_thinking():
    # Haiku 5.5 thinks before it writes and the thinking counts toward max_tokens,
    # so 2000 cut a 600-token report short.
    claude = DummyClaudeClient()
    bedrock = DummyBedrockClient()

    drive_report.ask_model(claude, "anthropic", "claude-x", "RULES", "PROMPT")
    drive_report.ask_model(bedrock, "bedrock", "model-x", "RULES", "PROMPT")

    assert drive_report.MAX_REPLY_TOKENS == 16000
    assert claude.requests[0]["max_tokens"] == 16000
    assert bedrock.requests[0]["inferenceConfig"]["maxTokens"] == 16000
    assert "output_config" not in claude.requests[0]  # effort stays at the model's default


def test_ask_model_with_usage_returns_the_token_counts_for_both_providers():
    # Bedrock and the Claude API name the counts differently; both come back in one form.
    for client, provider in ((DummyClaudeClient(text="C"), "anthropic"), (DummyBedrockClient(text="B"), "bedrock")):
        text, usage = drive_report.ask_model(client, provider, "m", "R", "P", with_usage=True)

        assert text in ("B", "C")
        assert usage == {"input_tokens": 5000, "output_tokens": 3000}


def test_athena_cost_bills_at_least_10_mb_then_by_the_mb():
    # 10 MB at $5 per TB is 10 / 1,048,576 x 5 = $0.0000477.
    assert drive_report.athena_cost_usd(82, 5.0) == pytest.approx(0.0000476837)
    assert drive_report.athena_cost_usd(0, 5.0) == pytest.approx(0.0000476837)
    # 50 MB is above the minimum, so it is billed as scanned.
    assert drive_report.athena_cost_usd(50 * 1024 ** 2, 5.0) == pytest.approx(0.0002384186)
    assert drive_report.athena_cost_usd(82, None) is None  # no price set


def test_llm_cost_is_input_tokens_plus_output_tokens_at_their_prices():
    # 5,000 x $0.10 / 1M + 3,000 x $0.50 / 1M = $0.0005 + $0.0015.
    assert drive_report.llm_cost_usd(5000, 3000, 0.10, 0.50) == pytest.approx(0.002)
    assert drive_report.llm_cost_usd(5000, 3000, None, 0.50) is None  # a price is not set


def test_query_athena_with_bytes_returns_the_bytes_of_each_query(monkeypatch):
    monkeypatch.setattr(drive_report.time, "sleep", lambda s: None)
    athena = DummyAthenaClient(states=["SUCCEEDED"], rows=[["failures"], ["123"]], bytes_scanned=2048)

    facts, bytes_by_query = drive_report.query_athena(athena, "2025Q1", SQL_DIR, "primary", with_bytes=True)

    assert facts["totals"] == [{"failures": 123}]
    assert bytes_by_query == {name: 2048 for name in drive_report.QUERY_FILES}


def test_make_report_returns_the_cost_of_the_run(monkeypatch):
    monkeypatch.setattr(drive_report.time, "sleep", lambda s: None)
    athena = DummyAthenaClient(states=["SUCCEEDED"], rows=[["failures"], ["123"]], bytes_scanned=82)

    report, facts, run_cost = drive_report.make_report(
        athena, DummyClaudeClient(), "2025Q1", SQL_DIR, SMART_CSV, "claude-x", "primary",
        provider="anthropic", athena_price_per_tb=5.0, input_price_per_mtok=0.10, output_price_per_mtok=0.50,
    )

    athena_costs = run_cost["athena_queries"]
    assert [query["name"] for query in athena_costs] == list(drive_report.QUERY_FILES)
    assert athena_costs[0] == {"name": "totals", "bytes_scanned": 82, "cost_usd": pytest.approx(0.0000476837)}
    assert run_cost["llm_call"] == {"input_tokens": 5000, "output_tokens": 3000, "cost_usd": pytest.approx(0.002)}
    assert run_cost["total_cost_usd"] == pytest.approx(4 * 0.0000476837 + 0.002)
    assert "athena_queries" not in json.dumps(facts)  # the costs are not sent to the model


def test_make_report_leaves_costs_empty_when_prices_are_not_set(monkeypatch):
    monkeypatch.setattr(drive_report.time, "sleep", lambda s: None)
    athena = DummyAthenaClient(states=["SUCCEEDED"], rows=[["failures"], ["123"]])

    report, facts, run_cost = drive_report.make_report(
        athena, DummyBedrockClient(), "2025Q1", SQL_DIR, SMART_CSV, "model-x", "primary",
    )

    assert run_cost["llm_call"]["input_tokens"] == 5000  # tokens are still recorded
    assert run_cost["llm_call"]["cost_usd"] is None
    assert run_cost["total_cost_usd"] is None


def test_ask_model_picks_provider():
    assert drive_report.ask_model(DummyBedrockClient(text="B"), "bedrock", "m", "R", "P") == "B"
    assert drive_report.ask_model(DummyClaudeClient(text="C"), "anthropic", "m", "R", "P") == "C"
    with pytest.raises(ValueError):
        drive_report.ask_model(DummyBedrockClient(), "openai", "m", "R", "P")


def test_save_then_load_report():
    """A saved report reads back unchanged, and a re-save overwrites the same keys."""
    s3 = DummyS3Client()
    facts = {"quarter": "2025Q1", "totals": [{"failures": 1}]}

    run_cost = {"athena_queries": [], "llm_call": {"input_tokens": 1, "output_tokens": 2, "cost_usd": None},
                "total_cost_usd": None}

    uris = drive_report.save_report(s3, "bucket", "reports/drivestats/", "2025Q1", "# R", facts, run_cost)
    drive_report.save_report(s3, "bucket", "reports/drivestats/", "2025Q1", "# R2", facts, run_cost)

    assert uris == ("s3://bucket/reports/drivestats/2025Q1.md",
                    "s3://bucket/reports/drivestats/2025Q1_facts.json",
                    "s3://bucket/reports/drivestats/2025Q1_cost.json")
    assert len(s3.objects) == 3
    assert drive_report.load_report(s3, "bucket", "reports/drivestats/", "2025Q1") == ("# R2", facts, run_cost)


def test_load_report_saved_before_costs_were_recorded():
    # Reports saved before this change have no cost file; they still load, with no cost.
    s3 = DummyS3Client()
    s3.put_object("bucket", "reports/2025Q1.md", b"# Old")
    s3.put_object("bucket", "reports/2025Q1_facts.json", b'{"quarter": "2025Q1"}')

    assert drive_report.load_report(s3, "bucket", "reports/", "2025Q1") == ("# Old", {"quarter": "2025Q1"}, None)


def test_load_report_missing_returns_none():
    assert drive_report.load_report(DummyS3Client(), "bucket", "reports/", "2025Q1") is None


def test_list_quarters_newest_first():
    s3 = DummyS3Client(keys=["_manifests/drivestats/2025Q1.json",
                             "_manifests/drivestats/2025Q2.json",
                             "_manifests/drivestats/"])  # folder placeholder, not a quarter
    assert drive_report.list_quarters(s3, "bucket", "_manifests/drivestats/") == ["2025Q2", "2025Q1"]


def test_make_report_end_to_end(monkeypatch):
    """Facts from Athena go into the prompt, and the report and facts come back."""
    monkeypatch.setattr(drive_report.time, "sleep", lambda s: None)
    athena = DummyAthenaClient(states=["SUCCEEDED"], rows=[["failures"], ["123"]])
    bedrock = DummyBedrockClient(text="# Report for 2025Q1")

    report, facts, run_cost = drive_report.make_report(
        athena, bedrock, "2025Q1", SQL_DIR, SMART_CSV, "model-x", "primary",
    )

    assert report == "# Report for 2025Q1"
    assert len(athena.started) == len(drive_report.QUERY_FILES)
    assert facts["totals"] == [{"failures": 123}]
    sent = bedrock.requests[0]["messages"][0]["content"][0]["text"]
    assert json.dumps(facts, indent=1) in sent


def test_make_report_with_claude_api(monkeypatch):
    """With provider 'anthropic', the report comes from the Claude API client."""
    monkeypatch.setattr(drive_report.time, "sleep", lambda s: None)
    athena = DummyAthenaClient(states=["SUCCEEDED"], rows=[["failures"], ["123"]])
    claude = DummyClaudeClient(text="# Claude report")

    report, facts, run_cost = drive_report.make_report(
        athena, claude, "2025Q1", SQL_DIR, SMART_CSV, "claude-x", "primary",
        provider="anthropic",
    )

    assert report == "# Claude report"
    assert json.dumps(facts, indent=1) in claude.requests[0]["messages"][0]["content"]
