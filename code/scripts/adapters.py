"""Adapter classes: one per external service the question-answering feature uses.

The pipeline in ask_drivestats.py only calls these classes' methods, so a
provider can be swapped and tests can pass fakes with the same methods.
No class here imports config: ask_factory.py creates them from the settings.
"""
from ask_types import LlmProvider
from drive_report import ask_model


class BedrockLlmClient:
    """Sends messages to a model on Amazon Bedrock."""

    def __init__(self, llm_client, model_id):
        """
        Args:
            llm_client: A boto3 'bedrock-runtime' client.
            model_id: Bedrock model or inference profile ID, e.g. BEDROCK_MODEL_ID.
        """
        self.llm_client = llm_client
        self.model_id = model_id
        self.provider = LlmProvider.BEDROCK  # copied into the Query History record

    def generate_reply(self, system_prompt, user_prompt, max_reply_tokens):
        """Send one message and return the LLM's reply text.

        Args:
            system_prompt: Instructions for the LLM.
            user_prompt: The user message.
            max_reply_tokens: Longest reply allowed.

        Returns:
            The reply text.
        """
        return ask_model(self.llm_client, self.provider.value, self.model_id,
                         system_prompt, user_prompt, max_reply_tokens)


class AnthropicLlmClient:
    """Sends messages to Claude through the Claude API. Same methods as BedrockLlmClient."""

    def __init__(self, llm_client, model_id):
        """
        Args:
            llm_client: An anthropic.Anthropic() client.
            model_id: Claude model ID, e.g. ANTHROPIC_MODEL_ID.
        """
        self.llm_client = llm_client
        self.model_id = model_id
        self.provider = LlmProvider.ANTHROPIC  # copied into the Query History record

    def generate_reply(self, system_prompt, user_prompt, max_reply_tokens):
        """Send one message and return the LLM's reply text.

        Args:
            system_prompt: Instructions for the LLM.
            user_prompt: The user message.
            max_reply_tokens: Longest reply allowed.

        Returns:
            The reply text.
        """
        return ask_model(self.llm_client, self.provider.value, self.model_id,
                         system_prompt, user_prompt, max_reply_tokens)
