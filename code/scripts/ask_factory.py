"""Wiring for the question page: creates the clients and adapters from the settings.

This is the only Phase 3 module that reads config. The Streamlit page and
run_ask.py call build_ask_dependencies(), and a later Lambda handler can call it
with settings read from its environment variables instead.
"""
import anthropic  # Anthropic's client for the Claude API
import boto3

from adapters import AnthropicLlmClient, AthenaQueryRunner, BedrockLlmClient, S3QueryHistoryStore
from ask_drivestats import build_schema_context
from drive_report import list_quarters

# Long enough for a query over one quarter, short enough to notice a stuck query.
QUERY_TIMEOUT_SECONDS = 120


def read_ask_settings():
    """Read the question page's settings from config (.env).

    Returns:
        A dict of settings, e.g. {'ask_aws_profile': 'drivestats-query', 'ask_max_rows': 50, ...}.
    """
    import config  # imported here, so tests can import this module without .env

    return {
        "ask_aws_profile": config.ASK_AWS_PROFILE,
        "ask_workgroup": config.ASK_WORKGROUP,
        "athena_price_per_tb": config.ATHENA_PRICE_PER_TB,
        "ask_max_rows": config.ASK_MAX_ROWS,
        "ask_prefix": config.ASK_PREFIX,
        "bucket": config.BUCKET,
        "llm_provider": config.LLM_PROVIDER,
        "model_id": config.MODEL_ID,
        "model_id_setting": config.MODEL_ID_SETTING,
        "bedrock_region": config.BEDROCK_REGION,
        "sql_dir": config.SQL_DIR,
        "smart_csv": config.SMART_CSV,
        "manifest_prefix": config.MANIFEST_PREFIX,
        "llm_input_price_per_mtok": config.LLM_INPUT_PRICE_PER_MTOK,
        "llm_output_price_per_mtok": config.LLM_OUTPUT_PRICE_PER_MTOK,
    }


def build_ask_dependencies(settings=None, make_session=boto3.Session, make_anthropic=anthropic.Anthropic):
    """Create everything answer_user_question() and the Query History need.

    Args:
        settings: Dict from read_ask_settings(); None reads them from config.
        make_session: Creates a boto3 session; tests pass a fake.
        make_anthropic: Creates a Claude API client; tests pass a fake.

    Returns:
        (query_runner, llm_client, history_store, schema_context, max_result_rows).

    Raises:
        ValueError: a required setting is empty. No client is created, so LLM-written
            SQL never runs without the app's role and the G3 Access Policy.
    """
    if settings is None:
        settings = read_ask_settings()

    required = [("ASK_AWS_PROFILE", settings["ask_aws_profile"]),
                ("ASK_WORKGROUP", settings["ask_workgroup"]),
                ("ATHENA_PRICE_PER_TB", settings["athena_price_per_tb"]),
                (settings["model_id_setting"], settings["model_id"]),
                ("DRIVE_BUCKET", settings["bucket"])]
    missing = [name for name, value in required if not value]
    if missing:
        raise ValueError(f"Set {', '.join(missing)} in .env before starting the question page.")

    # Athena and S3 run as the app's role, so the G3 Access Policy limits every query and write.
    role_session = make_session(profile_name=settings["ask_aws_profile"])
    query_runner = AthenaQueryRunner(role_session.client("athena"), settings["ask_workgroup"],
                                     settings["athena_price_per_tb"], QUERY_TIMEOUT_SECONDS)
    history_store = S3QueryHistoryStore(role_session.client("s3"), settings["bucket"],
                                        settings["ask_prefix"])

    # Your default credentials, for the calls the role is not allowed to make.
    default_session = make_session()

    if settings["llm_provider"] == "anthropic":
        # reads ANTHROPIC_API_KEY, which config loaded from .env
        llm_client = AnthropicLlmClient(make_anthropic(), settings["model_id"],
                                        settings["llm_input_price_per_mtok"], settings["llm_output_price_per_mtok"])
    else:
        # The role may only use Athena, Glue and S3, so Bedrock uses your default credentials.
        bedrock = default_session.client("bedrock-runtime", region_name=settings["bedrock_region"])
        llm_client = BedrockLlmClient(bedrock, settings["model_id"],
                                      settings["llm_input_price_per_mtok"], settings["llm_output_price_per_mtok"])

    # The SQL Writer is told which quarters are loaded, so it refuses questions about other months.
    # The role cannot list the done-markers, so they are listed with your credentials, as the report page does.
    loaded_quarters = list_quarters(default_session.client("s3"), settings["bucket"],
                                    settings["manifest_prefix"])
    schema_context = build_schema_context(settings["sql_dir"], settings["smart_csv"], loaded_quarters)
    return query_runner, llm_client, history_store, schema_context, settings["ask_max_rows"]
