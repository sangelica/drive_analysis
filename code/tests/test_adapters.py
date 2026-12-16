"""Tests for the adapters, using dummy clients instead of Bedrock, the Claude API or Athena."""
from types import SimpleNamespace  # a plain object whose attributes are set by keyword

import pytest

import json

from adapters import (QUERY_RECORD_FIELDS, AnthropicLlmClient, AthenaQueryRunner,
                      BedrockLlmClient, S3QueryHistoryStore)
from ask_types import AskStatus, AthenaQueryStoppedError, LlmProvider
from drive_report import MIN_BILLED_BYTES
from test_run_athena import DummyAthena


class DummyBedrock:
    """Stands in for a boto3 'bedrock-runtime' client and records the converse() call."""

    def __init__(self, reply_text):
        self.reply_text = reply_text
        self.calls = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": self.reply_text}]}},
            "usage": {"inputTokens": 5000, "outputTokens": 3000, "totalTokens": 8000},
        }


class DummyAnthropic:
    """Stands in for anthropic.Anthropic() and records the messages.create() call."""

    def __init__(self, reply_text):
        self.reply_text = reply_text
        self.calls = []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        block = SimpleNamespace(type="text", text=self.reply_text)
        return SimpleNamespace(stop_reason="end_turn", content=[block],
                               usage=SimpleNamespace(input_tokens=5000, output_tokens=3000))


def test_bedrock_client_sends_its_model_id_and_returns_the_reply():
    dummy = DummyBedrock("<sql>SELECT 1</sql>")
    client = BedrockLlmClient(dummy, "test-bedrock-model")

    reply = client.generate_reply("system text", "user text", 100)

    assert reply.text == "<sql>SELECT 1</sql>"
    assert dummy.calls[0]["modelId"] == "test-bedrock-model"
    assert dummy.calls[0]["system"] == [{"text": "system text"}]
    assert dummy.calls[0]["inferenceConfig"]["maxTokens"] == 100
    assert dummy.calls[0]["inferenceConfig"]["temperature"] == 0.2
    assert client.provider == LlmProvider.BEDROCK


def test_anthropic_client_sends_its_model_id_and_returns_the_reply():
    dummy = DummyAnthropic("<sql>SELECT 1</sql>")
    client = AnthropicLlmClient(dummy, "test-claude-model")

    reply = client.generate_reply("system text", "user text", 100)

    assert reply.text == "<sql>SELECT 1</sql>"
    assert dummy.calls[0]["model"] == "test-claude-model"
    assert dummy.calls[0]["system"] == "system text"
    assert dummy.calls[0]["max_tokens"] == 100
    assert "temperature" not in dummy.calls[0]  # the Claude API client rejects it
    assert client.provider == LlmProvider.ANTHROPIC


@pytest.mark.parametrize("client_class, dummy_class", [(BedrockLlmClient, DummyBedrock),
                                                       (AnthropicLlmClient, DummyAnthropic)])
def test_llm_clients_return_the_tokens_and_cost_of_the_call(client_class, dummy_class):
    client = client_class(dummy_class("reply"), "test-model", input_price_per_mtok=0.10, output_price_per_mtok=0.50)

    reply = client.generate_reply("system text", "user text", 100)

    assert reply.input_tokens == 5000
    assert reply.output_tokens == 3000
    assert reply.cost_usd == pytest.approx(0.002)  # 5,000 x $0.10 / 1M + 3,000 x $0.50 / 1M


def test_llm_client_cost_is_none_when_prices_are_not_set():
    reply = AnthropicLlmClient(DummyAnthropic("reply"), "test-model").generate_reply("s", "u", 100)

    assert reply.input_tokens == 5000
    assert reply.cost_usd is None


# --- AthenaQueryRunner ---

MB = 1024 ** 2
TB = 1024 ** 4


def make_runner(athena):
    return AthenaQueryRunner(athena, "test_workgroup", price_usd_per_tb=5.0, query_timeout_seconds=10)


def test_query_runner_returns_rows_bytes_and_cost():
    runner = make_runner(DummyAthena(bytes_scanned=TB // 1024))  # 1 GB

    result = runner.run_query("SELECT 1")

    assert result.result_rows == [{"month": 1, "failures": 310}]
    assert result.bytes_scanned == TB // 1024
    assert result.cost_usd == pytest.approx(5.0 / 1024)


def test_query_runner_runs_in_the_allowed_database_and_workgroup():
    athena = DummyAthena()
    make_runner(athena).run_query("SELECT 1")

    assert athena.start_calls[0]["WorkGroup"] == "test_workgroup"
    assert athena.start_calls[0]["QueryExecutionContext"]["Database"] == "db_smart_logs"


def test_query_runner_charges_the_minimum_for_a_small_scan():
    result = make_runner(DummyAthena(bytes_scanned=82)).run_query("SELECT 1")
    assert result.cost_usd == pytest.approx(5.0 * MIN_BILLED_BYTES / TB)


def test_query_runner_rounds_a_scan_up_to_the_next_megabyte():
    result = make_runner(DummyAthena(bytes_scanned=MIN_BILLED_BYTES + 1)).run_query("SELECT 1")
    assert result.cost_usd == pytest.approx(5.0 * (MIN_BILLED_BYTES + MB) / TB)


def test_query_runner_raises_stopped_at_the_scan_cap():
    athena = DummyAthena(state="CANCELLED", reason="Bytes scanned limit was exceeded")
    with pytest.raises(AthenaQueryStoppedError):
        make_runner(athena).run_query("SELECT 1")


@pytest.mark.parametrize("state, reason", [
    ("FAILED", "COLUMN_NOT_FOUND: Column 'modle' cannot be resolved"),
    ("CANCELLED", "Query was cancelled by user"),  # a stop button, not the scan cap
])
def test_query_runner_passes_other_errors_on(state, reason):
    athena = DummyAthena(state=state, reason=reason)
    with pytest.raises(RuntimeError) as error:
        make_runner(athena).run_query("SELECT 1")
    assert not isinstance(error.value, AthenaQueryStoppedError)
    assert reason in str(error.value)


# --- S3QueryHistoryStore ---

class DummyS3:
    """Stands in for a boto3 S3 client and records each put_object() call."""

    def __init__(self):
        self.put_calls = []

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        return {}


def make_ask_result(**changes):
    """An ask_result as answer_user_question returns it, with every key filled in."""
    ask_result = {
        "user_question": "How many drives failed in March 2025?",
        "asked_at_utc": "2026-12-11T14:03:22Z",
        "status": AskStatus.OK,
        "failure_reason": None,
        "sql_query": "SELECT SUM(failure) AS failures FROM db_smart_logs.drivestats WHERE year = 2025 LIMIT 50",
        "sql_assumption": "March means month = 3.",
        "result_rows": [{"failures": 368}],
        "bytes_scanned": 4664,
        "cost_usd": 0.0000477,
        "answer_text": "368 drives failed in March 2025.",
        "query_explanation": "The query added up the failure flags for March 2025.",
        "llm_model_id": "test-model",
        "llm_provider": LlmProvider.ANTHROPIC,
        "sql_writer_input_tokens": 4200,
        "sql_writer_output_tokens": 180,
        "sql_writer_cost_usd": 0.00051,
        "answer_writer_input_tokens": 1900,
        "answer_writer_output_tokens": 220,
        "answer_writer_cost_usd": 0.0003,
        "total_cost_usd": 0.0008577,
    }
    ask_result.update(changes)
    return ask_result


def saved_record(s3):
    """The JSON record written by the last put_object() call, as a dict."""
    return json.loads(s3.put_calls[-1]["Body"])


def test_record_key_replaces_colons_with_dashes():
    store = S3QueryHistoryStore(DummyS3(), "test-bucket", "asks/drivestats/")
    assert store._build_record_key("2026-12-11T14:03:22Z") == "asks/drivestats/2026-12-11T14-03-22Z.json"


def test_save_writes_exactly_the_sixteen_record_fields():
    s3 = DummyS3()
    S3QueryHistoryStore(s3, "test-bucket", "asks/drivestats/").save_query_record(make_ask_result())

    record = saved_record(s3)
    assert len(QUERY_RECORD_FIELDS) == 16
    assert set(record) == set(QUERY_RECORD_FIELDS)
    assert record["user_question"] == "How many drives failed in March 2025?"
    assert record["bytes_scanned"] == 4664


def test_save_logs_the_tokens_and_costs_of_each_llm_call():
    s3 = DummyS3()
    S3QueryHistoryStore(s3, "test-bucket", "asks/drivestats/").save_query_record(make_ask_result())

    record = saved_record(s3)
    assert record["sql_writer_input_tokens"] == 4200
    assert record["sql_writer_output_tokens"] == 180
    assert record["answer_writer_input_tokens"] == 1900
    assert record["answer_writer_output_tokens"] == 220
    assert record["sql_writer_cost_usd"] == 0.00051
    assert record["answer_writer_cost_usd"] == 0.0003
    assert record["total_cost_usd"] == 0.0008577


def test_save_does_not_store_the_answer_or_rows():
    s3 = DummyS3()
    S3QueryHistoryStore(s3, "test-bucket", "asks/drivestats/").save_query_record(make_ask_result())

    body = s3.put_calls[-1]["Body"].decode("utf-8")
    for key in ("answer_text", "result_rows", "sql_assumption", "query_explanation"):
        assert key not in body
    assert "368 drives failed" not in body


def test_save_writes_status_and_provider_as_plain_text():
    s3 = DummyS3()
    S3QueryHistoryStore(s3, "test-bucket", "asks/drivestats/").save_query_record(make_ask_result())

    record = saved_record(s3)
    assert record["status"] == "ok"
    assert record["llm_provider"] == "anthropic"


def test_save_puts_the_record_in_the_bucket_and_returns_its_key():
    s3 = DummyS3()
    store = S3QueryHistoryStore(s3, "test-bucket", "asks/drivestats/")

    record_s3_key = store.save_query_record(make_ask_result())

    assert record_s3_key == "asks/drivestats/2026-12-11T14-03-22Z.json"
    assert s3.put_calls[0]["Bucket"] == "test-bucket"
    assert s3.put_calls[0]["Key"] == record_s3_key
    assert s3.put_calls[0]["ContentType"] == "application/json"


def test_save_keeps_none_for_a_run_that_stopped_early():
    s3 = DummyS3()
    ask_result = make_ask_result(status=AskStatus.NO_SQL, failure_reason="The data has no drive prices.",
                                 sql_query=None, sql_assumption=None, result_rows=None, bytes_scanned=None,
                                 cost_usd=None, answer_text=None, query_explanation=None)

    S3QueryHistoryStore(s3, "test-bucket", "asks/drivestats/").save_query_record(ask_result)

    record = saved_record(s3)
    assert record["status"] == "no_sql"
    assert record["failure_reason"] == "The data has no drive prices."
    assert record["sql_query"] is None
    assert record["cost_usd"] is None
