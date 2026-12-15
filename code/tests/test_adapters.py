"""Tests for the adapters, using dummy clients instead of Bedrock, the Claude API or Athena."""
from types import SimpleNamespace  # a plain object whose attributes are set by keyword

import pytest

from adapters import MIN_BILLED_BYTES, AnthropicLlmClient, AthenaQueryRunner, BedrockLlmClient
from ask_types import AthenaQueryStoppedError, LlmProvider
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
        return SimpleNamespace(stop_reason="end_turn", content=[block])


def test_bedrock_client_sends_its_model_id_and_returns_the_reply():
    dummy = DummyBedrock("<sql>SELECT 1</sql>")
    client = BedrockLlmClient(dummy, "test-bedrock-model")

    reply = client.generate_reply("system text", "user text", 100)

    assert reply == "<sql>SELECT 1</sql>"
    assert dummy.calls[0]["modelId"] == "test-bedrock-model"
    assert dummy.calls[0]["system"] == [{"text": "system text"}]
    assert dummy.calls[0]["inferenceConfig"]["maxTokens"] == 100
    assert dummy.calls[0]["inferenceConfig"]["temperature"] == 0.2
    assert client.provider == LlmProvider.BEDROCK


def test_anthropic_client_sends_its_model_id_and_returns_the_reply():
    dummy = DummyAnthropic("<sql>SELECT 1</sql>")
    client = AnthropicLlmClient(dummy, "test-claude-model")

    reply = client.generate_reply("system text", "user text", 100)

    assert reply == "<sql>SELECT 1</sql>"
    assert dummy.calls[0]["model"] == "test-claude-model"
    assert dummy.calls[0]["system"] == "system text"
    assert dummy.calls[0]["max_tokens"] == 100
    assert "temperature" not in dummy.calls[0]  # the Claude API client rejects it
    assert client.provider == LlmProvider.ANTHROPIC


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
    runner = make_runner(DummyAthena())
    assert runner._calculate_cost_usd(82) == pytest.approx(5.0 * MIN_BILLED_BYTES / TB)


def test_query_runner_rounds_a_scan_up_to_the_next_megabyte():
    runner = make_runner(DummyAthena())
    assert runner._calculate_cost_usd(MIN_BILLED_BYTES + 1) == pytest.approx(5.0 * (MIN_BILLED_BYTES + MB) / TB)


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
