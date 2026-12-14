"""Tests for the LLM client adapters, using dummy clients instead of Bedrock or the Claude API."""
from types import SimpleNamespace  # a plain object whose attributes are set by keyword

from adapters import AnthropicLlmClient, BedrockLlmClient
from ask_types import LlmProvider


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
