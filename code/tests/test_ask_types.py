"""Tests for ask_types.py: the enum values are saved as plain text in the Query History."""
from ask_types import AskStatus, LlmProvider


def test_ask_status_values_are_plain_text():
    assert [s.value for s in AskStatus] == ["ok", "no_sql", "rejected", "stopped"]
    assert AskStatus.OK == "ok"  # a str enum compares equal to its text


def test_llm_provider_values_match_the_setting():
    assert [p.value for p in LlmProvider] == ["bedrock", "anthropic"]
