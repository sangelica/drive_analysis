"""Adapter classes: one per external service the question-answering feature uses (Athena and the LLM).

The pipeline in ask_drivestats.py only calls these classes' methods, so a
provider can be swapped and tests can pass fakes with the same methods.
No class here imports config: ask_factory.py creates them from the settings.
"""
import math

from ask_types import ALLOWED_DATABASE, AthenaQueryResult, AthenaQueryStoppedError, LlmProvider
from drive_report import ask_model, run_athena

# Athena bills each query for the bytes it scanned, rounded up to the next
# megabyte, with a 10 MB minimum. Its price is per terabyte (1024 ** 4 bytes).
BYTES_PER_MB = 1024 ** 2
BYTES_PER_TB = 1024 ** 4
MIN_BILLED_BYTES = 10 * BYTES_PER_MB

# Athena's reason when the workgroup's scan cap (G2) stops a query. A query
# cancelled for another reason, e.g. by a user, has a different reason.
SCAN_CAP_REASON = "Bytes scanned limit was exceeded"


class AthenaQueryRunner:
    """Query Runner: runs validated queries in the question page's Athena workgroup."""

    def __init__(self, athena_client, workgroup_name, price_usd_per_tb, query_timeout_seconds,
                 results_s3_location=None):
        """
        Args:
            athena_client: A boto3 Athena client, created with the app role's profile.
            workgroup_name: Workgroup with the G2 Scan Cap, e.g. ASK_WORKGROUP.
            price_usd_per_tb: Athena price in US dollars per terabyte, e.g. ATHENA_PRICE_PER_TB.
            query_timeout_seconds: How long to wait for a query.
            results_s3_location: S3 location for results; None uses the workgroup's setting.
        """
        self.athena_client = athena_client
        self.workgroup_name = workgroup_name
        self.price_usd_per_tb = price_usd_per_tb
        self.query_timeout_seconds = query_timeout_seconds
        self.results_s3_location = results_s3_location

    def run_query(self, sql_query):
        """Run one validated query and return its rows, bytes scanned and cost.

        Args:
            sql_query: Query from validate_sql_query().

        Returns:
            An AthenaQueryResult.

        Raises:
            AthenaQueryStoppedError: the G2 Scan Cap stopped the query.
            RuntimeError: Athena failed or cancelled the query for another reason.
            TimeoutError: the query did not finish in time.
        """
        try:
            rows, bytes_scanned = run_athena(
                self.athena_client, sql_query, self.workgroup_name, self.results_s3_location,
                self.query_timeout_seconds, with_bytes=True, database=ALLOWED_DATABASE,
            )
        except RuntimeError as error:
            if SCAN_CAP_REASON in str(error):
                raise AthenaQueryStoppedError(str(error)) from error
            raise  # any other failure is passed on and becomes AskStatus.FAILED
        return AthenaQueryResult(result_rows=rows, bytes_scanned=bytes_scanned,
                                 cost_usd=self._calculate_cost_usd(bytes_scanned))

    def _calculate_cost_usd(self, bytes_scanned):
        """Return what Athena charges for one query, e.g. 82 bytes -> 10 MB billed -> $0.0000477."""
        billed_bytes = math.ceil(bytes_scanned / BYTES_PER_MB) * BYTES_PER_MB
        billed_bytes = max(billed_bytes, MIN_BILLED_BYTES)
        return billed_bytes / BYTES_PER_TB * self.price_usd_per_tb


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
