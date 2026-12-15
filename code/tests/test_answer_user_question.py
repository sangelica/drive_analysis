"""Tests for the Answer Writer and the whole pipeline (answer_user_question), using fakes.

The fakes have the same methods as the real adapters, so no LLM or Athena is called.
"""
import json

from ask_drivestats import ANSWER_WRITER_RULES, answer_user_question, generate_answer_from_rows
from ask_types import AskStatus, AthenaQueryResult, AthenaQueryStoppedError, LlmProvider

VALID_SQL_REPLY = ("<sql>SELECT month, SUM(failure) AS failures FROM db_smart_logs.drivestats "
                   "WHERE year = 2025 GROUP BY month</sql><assumption>None</assumption>")
ANSWER_REPLY = ("<answer>March 2025 had the most failures, with 400.</answer>"
                "<explanation>The query counted failures for each month of 2025.</explanation>")
ROWS = [{"month": 1, "failures": 310}, {"month": 3, "failures": 400}]


class FakeLlmClient:
    """Returns the canned replies in order, one per generate_reply() call."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.model_id = "test-model"
        self.provider = LlmProvider.ANTHROPIC

    def generate_reply(self, system_prompt, user_prompt, max_reply_tokens):
        self.calls.append((system_prompt, user_prompt, max_reply_tokens))
        return self.replies.pop(0)


class FakeQueryRunner:
    """Returns canned rows, or raises the given error, and records each query it receives."""

    def __init__(self, rows=None, error=None):
        self.rows = rows
        self.error = error
        self.queries = []

    def run_query(self, sql_query):
        self.queries.append(sql_query)
        if self.error is not None:
            raise self.error
        return AthenaQueryResult(result_rows=self.rows, bytes_scanned=82, cost_usd=0.00005)


def ask(llm, runner, max_result_rows=50):
    return answer_user_question(runner, llm, "Which month had the most failures?", "SCHEMA TEXT",
                                max_result_rows)


# --- generate_answer_from_rows ---

def test_answer_writer_returns_the_answer_and_explanation():
    llm = FakeLlmClient(ANSWER_REPLY)

    result = generate_answer_from_rows(llm, "Which month?", "SELECT ...", ROWS, 50)

    assert result == {
        "answer_text": "March 2025 had the most failures, with 400.",
        "query_explanation": "The query counted failures for each month of 2025.",
    }


def test_answer_writer_sends_the_rules_question_query_and_rows():
    llm = FakeLlmClient(ANSWER_REPLY)

    generate_answer_from_rows(llm, "Which month?", "SELECT month FROM t", ROWS, 50)

    system_prompt, user_prompt, _ = llm.calls[0]
    assert system_prompt == ANSWER_WRITER_RULES
    assert "Use only numbers that appear in the result rows" in system_prompt
    assert "Which month?" in user_prompt
    assert "SELECT month FROM t" in user_prompt
    assert json.dumps(ROWS[1]) in user_prompt


def test_answer_writer_sends_at_most_max_result_rows():
    llm = FakeLlmClient(ANSWER_REPLY)
    rows = [{"month": month, "failures": month * 10} for month in range(1, 13)]

    generate_answer_from_rows(llm, "Which month?", "SELECT ...", rows, 3)

    _, user_prompt, _ = llm.calls[0]
    assert json.dumps(rows[2]) in user_prompt
    assert json.dumps(rows[3]) not in user_prompt
    assert "first 3 of 12 rows" in user_prompt


def test_answer_writer_handles_a_reply_in_the_wrong_format():
    llm = FakeLlmClient("March had the most failures.")

    result = generate_answer_from_rows(llm, "Which month?", "SELECT ...", ROWS, 50)

    assert result["answer_text"] == "The LLM reply contained no answer."
    assert result["query_explanation"] is None


# --- answer_user_question: the five paths ---

def test_ok_path_runs_the_validated_query_and_answers():
    llm = FakeLlmClient(VALID_SQL_REPLY, ANSWER_REPLY)
    runner = FakeQueryRunner(rows=ROWS)

    result = ask(llm, runner)

    assert result["status"] == AskStatus.OK
    assert result["failure_reason"] is None
    assert runner.queries == [result["sql_query"]]
    assert result["sql_query"].endswith("LIMIT 50")  # the validated query, not the raw one
    assert result["result_rows"] == ROWS
    assert result["bytes_scanned"] == 82
    assert result["cost_usd"] == 0.00005
    assert result["answer_text"] == "March 2025 had the most failures, with 400."
    assert result["query_explanation"] == "The query counted failures for each month of 2025."
    assert result["llm_model_id"] == "test-model"
    assert result["llm_provider"] == LlmProvider.ANTHROPIC
    assert result["user_question"] == "Which month had the most failures?"
    assert result["asked_at_utc"].endswith("Z")


def test_no_sql_path_stops_before_athena():
    llm = FakeLlmClient("<no_sql>The table holds no drive prices.</no_sql>")
    runner = FakeQueryRunner(rows=ROWS)

    result = ask(llm, runner)

    assert result["status"] == AskStatus.NO_SQL
    assert result["failure_reason"] == "The table holds no drive prices."
    assert result["sql_query"] is None
    assert runner.queries == []
    assert len(llm.calls) == 1  # no Answer Writer call
    assert result["result_rows"] is None and result["answer_text"] is None


def test_rejected_path_keeps_the_query_but_never_runs_it():
    llm = FakeLlmClient("<sql>DROP TABLE db_smart_logs.drivestats</sql>")
    runner = FakeQueryRunner(rows=ROWS)

    result = ask(llm, runner)

    assert result["status"] == AskStatus.REJECTED
    assert result["failure_reason"] == "The query must be a SELECT or WITH statement."
    assert result["sql_query"] == "DROP TABLE db_smart_logs.drivestats"
    assert runner.queries == []
    assert len(llm.calls) == 1
    assert result["result_rows"] is None and result["answer_text"] is None


def test_stopped_path_records_the_scan_cap():
    llm = FakeLlmClient(VALID_SQL_REPLY)
    runner = FakeQueryRunner(error=AthenaQueryStoppedError(
        "Athena query CANCELLED: Bytes scanned limit was exceeded"))

    result = ask(llm, runner)

    assert result["status"] == AskStatus.STOPPED
    assert "Bytes scanned limit was exceeded" in result["failure_reason"]
    assert len(llm.calls) == 1
    assert result["result_rows"] is None and result["answer_text"] is None


def test_failed_path_records_athenas_reason():
    llm = FakeLlmClient(VALID_SQL_REPLY)
    runner = FakeQueryRunner(error=RuntimeError(
        "Athena query FAILED: COLUMN_NOT_FOUND: Column 'modle' cannot be resolved"))

    result = ask(llm, runner)

    assert result["status"] == AskStatus.FAILED
    assert "COLUMN_NOT_FOUND" in result["failure_reason"]
    assert len(llm.calls) == 1
    assert result["result_rows"] is None and result["answer_text"] is None
