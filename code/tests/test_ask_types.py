"""Tests for ask_types.py: the enum values are saved as plain text in the Query History."""
from ask_types import ALLOWED_DATABASE, ALLOWED_TABLE_NAME, AskStatus, LlmProvider


def test_ask_status_values_are_plain_text():
    assert [s.value for s in AskStatus] == ["ok", "no_sql", "no_data", "rejected", "stopped", "failed"]
    assert AskStatus.OK == "ok"  # a str enum compares equal to its text


def test_allowed_table_is_built_from_the_allowed_database():
    assert ALLOWED_DATABASE == "db_smart_logs"
    assert ALLOWED_TABLE_NAME == "db_smart_logs.drivestats"


def test_llm_provider_values_match_the_setting():
    assert [p.value for p in LlmProvider] == ["bedrock", "anthropic"]
