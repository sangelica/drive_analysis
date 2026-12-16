"""Adapter classes: one per external service the question-answering feature uses (Athena, the LLM and S3).

The pipeline in ask_drivestats.py only calls these classes' methods, so a
provider can be swapped and tests can pass fakes with the same methods.
No class here imports config: ask_factory.py creates them from the settings.
"""
import json

from ask_types import ALLOWED_DATABASE, AskStatus, AthenaQueryResult, AthenaQueryStoppedError, LlmProvider, LlmReply
from drive_report import ask_model, athena_cost_usd, llm_cost_usd, run_athena

# Athena's reason when the workgroup's scan cap (G2) stops a query. A query
# cancelled for another reason, e.g. by a user, has a different reason.
SCAN_CAP_REASON = "Bytes scanned limit was exceeded"

# The ask_result keys saved in each Query History record. The answer and the rows
# are left out, because re-running the saved SQL query reproduces them.
# cost_usd is the Athena query's cost, and total_cost_usd adds the LLM calls to it.
QUERY_RECORD_FIELDS = ("asked_at_utc", "user_question", "sql_query", "status", "failure_reason",
                       "bytes_scanned", "cost_usd", "llm_model_id", "llm_provider",
                       "sql_writer_input_tokens", "sql_writer_output_tokens", "sql_writer_cost_usd",
                       "answer_writer_input_tokens", "answer_writer_output_tokens", "answer_writer_cost_usd",
                       "total_cost_usd")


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
                                 cost_usd=athena_cost_usd(bytes_scanned, self.price_usd_per_tb))


class BedrockLlmClient:
    """Sends messages to a model on Amazon Bedrock."""

    def __init__(self, llm_client, model_id, input_price_per_mtok=None, output_price_per_mtok=None):
        """
        Args:
            llm_client: A boto3 'bedrock-runtime' client.
            model_id: Bedrock model or inference profile ID, e.g. BEDROCK_MODEL_ID.
            input_price_per_mtok: Price per million input tokens, e.g. LLM_INPUT_PRICE_PER_MTOK.
            output_price_per_mtok: Price per million output tokens, e.g. LLM_OUTPUT_PRICE_PER_MTOK.
                A price that is None leaves each reply's cost as None.
        """
        self.llm_client = llm_client
        self.model_id = model_id
        self.provider = LlmProvider.BEDROCK  # copied into the Query History record
        self.input_price_per_mtok = input_price_per_mtok
        self.output_price_per_mtok = output_price_per_mtok

    def generate_reply(self, system_prompt, user_prompt, max_reply_tokens):
        """Send one message and return the LLM's reply with its tokens and cost.

        Args:
            system_prompt: Instructions for the LLM.
            user_prompt: The user message.
            max_reply_tokens: Longest reply allowed.

        Returns:
            An LlmReply, e.g. LlmReply(text='<sql>...</sql>', input_tokens=4200, output_tokens=180, cost_usd=0.00051).
        """
        text, usage = ask_model(self.llm_client, self.provider.value, self.model_id,
                                system_prompt, user_prompt, max_reply_tokens, with_usage=True)
        return LlmReply(text=text, input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
                        cost_usd=llm_cost_usd(usage["input_tokens"], usage["output_tokens"],
                                              self.input_price_per_mtok, self.output_price_per_mtok))


class AnthropicLlmClient:
    """Sends messages to Claude through the Claude API. Same methods as BedrockLlmClient."""

    def __init__(self, llm_client, model_id, input_price_per_mtok=None, output_price_per_mtok=None):
        """
        Args:
            llm_client: An anthropic.Anthropic() client.
            model_id: Claude model ID, e.g. ANTHROPIC_MODEL_ID.
            input_price_per_mtok: Price per million input tokens, e.g. LLM_INPUT_PRICE_PER_MTOK.
            output_price_per_mtok: Price per million output tokens, e.g. LLM_OUTPUT_PRICE_PER_MTOK.
                A price that is None leaves each reply's cost as None.
        """
        self.llm_client = llm_client
        self.model_id = model_id
        self.provider = LlmProvider.ANTHROPIC  # copied into the Query History record
        self.input_price_per_mtok = input_price_per_mtok
        self.output_price_per_mtok = output_price_per_mtok

    def generate_reply(self, system_prompt, user_prompt, max_reply_tokens):
        """Send one message and return the LLM's reply with its tokens and cost.

        Args:
            system_prompt: Instructions for the LLM.
            user_prompt: The user message.
            max_reply_tokens: Longest reply allowed.

        Returns:
            An LlmReply, e.g. LlmReply(text='<sql>...</sql>', input_tokens=4200, output_tokens=180, cost_usd=0.00051).
        """
        text, usage = ask_model(self.llm_client, self.provider.value, self.model_id,
                                system_prompt, user_prompt, max_reply_tokens, with_usage=True)
        return LlmReply(text=text, input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
                        cost_usd=llm_cost_usd(usage["input_tokens"], usage["output_tokens"],
                                              self.input_price_per_mtok, self.output_price_per_mtok))


class S3QueryHistoryStore:
    """Query History: saves one JSON record per question to S3, to track costs and reuse questions."""

    def __init__(self, s3_client, bucket_name, history_prefix):
        """
        Args:
            s3_client: A boto3 S3 client, created with the app role's profile.
            bucket_name: Bucket name, e.g. BUCKET.
            history_prefix: Folder in the bucket, e.g. 'asks/drivestats/'.
        """
        self.s3_client = s3_client
        self.bucket_name = bucket_name
        self.history_prefix = history_prefix

    def save_query_record(self, ask_result):
        """Save the Query History fields of one run, and nothing else.

        Args:
            ask_result: Dict returned by answer_user_question().

        Returns:
            The S3 key of the saved record, e.g. 'asks/drivestats/2026-12-11T14-03-22Z.json'.
        """
        record = {field: ask_result[field] for field in QUERY_RECORD_FIELDS}
        # Enums are saved by their value, e.g. AskStatus.OK -> 'ok'.
        record["status"] = AskStatus(record["status"]).value
        record["llm_provider"] = LlmProvider(record["llm_provider"]).value

        record_s3_key = self._build_record_key(record["asked_at_utc"])
        self.s3_client.put_object(Bucket=self.bucket_name, Key=record_s3_key,
                                  Body=json.dumps(record, indent=2).encode("utf-8"),
                                  ContentType="application/json")
        return record_s3_key

    def _build_record_key(self, asked_at_utc):
        """Return the record's S3 key; colons become dashes, because some tools mishandle them in keys.

        Example: '2026-12-11T14:03:22Z' -> 'asks/drivestats/2026-12-11T14-03-22Z.json'.
        """
        return f"{self.history_prefix}{asked_at_utc.replace(':', '-')}.json"
