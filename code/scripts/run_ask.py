"""Answer sample questions end to end from the command line: SQL Writer, G1, Athena, Answer Writer.

This is the manual check of build step 4, before any UI is built. Each question
costs two LLM calls and one Athena query, which runs in the question page's
workgroup (1 GB scan cap) under the app's role, so the same guards apply as on
the page.

Run from the project root, with ASK_AWS_PROFILE, ASK_WORKGROUP, ATHENA_PRICE_PER_TB
and the provider's model ID set in .env:
    python code/scripts/run_ask.py
    python code/scripts/run_ask.py --question "How many drives failed in March 2025?"
"""
import argparse

import anthropic  # Anthropic's client for the Claude API
import boto3

from adapters import AnthropicLlmClient, AthenaQueryRunner, BedrockLlmClient
from ask_drivestats import answer_user_question, build_schema_context
from run_sql_writer import SAMPLE_QUESTIONS

# The first three sample questions; their answers can be checked against
# data/sample_reports/2025Q1_facts.json.
CHECK_QUESTIONS = SAMPLE_QUESTIONS[:3]

# Long enough for a query over one quarter, short enough to notice a stuck query.
QUERY_TIMEOUT_SECONDS = 120


def parse_args(argv=None):
    """Read run_ask's options from the command line.

    Args:
        argv: Argument list to parse; None (the default) reads sys.argv.

    Returns:
        An argparse.Namespace with question.
    """
    parser = argparse.ArgumentParser(description="Answer sample questions end to end with Athena and the LLM.")
    parser.add_argument("--question", help="Ask only this question instead of the three check questions")
    return parser.parse_args(argv)


def main():
    from config import (ASK_AWS_PROFILE, ASK_MAX_ROWS, ASK_WORKGROUP, ATHENA_PRICE_PER_TB,
                        BEDROCK_REGION, LLM_PROVIDER, MODEL_ID, MODEL_ID_SETTING, SMART_CSV, SQL_DIR)

    args = parse_args()
    # Every setting must be in .env; without ASK_AWS_PROFILE the query would run as your own IAM user.
    for name, value in [("ASK_AWS_PROFILE", ASK_AWS_PROFILE), ("ASK_WORKGROUP", ASK_WORKGROUP),
                        ("ATHENA_PRICE_PER_TB", ATHENA_PRICE_PER_TB), (MODEL_ID_SETTING, MODEL_ID)]:
        if not value:
            raise SystemExit(f"{name} is not set in .env or the environment")

    # Athena runs as the app's role, so the G3 Access Policy limits every query.
    role_session = boto3.Session(profile_name=ASK_AWS_PROFILE)
    query_runner = AthenaQueryRunner(role_session.client("athena"), ASK_WORKGROUP,
                                     ATHENA_PRICE_PER_TB, QUERY_TIMEOUT_SECONDS)

    if LLM_PROVIDER == "anthropic":
        # reads ANTHROPIC_API_KEY, which config loaded from .env
        llm_client = AnthropicLlmClient(anthropic.Anthropic(), MODEL_ID)
    else:
        # The role may only use Athena, Glue and S3, so Bedrock uses your default credentials.
        bedrock = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION)  # None = default region
        llm_client = BedrockLlmClient(bedrock, MODEL_ID)

    schema_context = build_schema_context(SQL_DIR, SMART_CSV)
    questions = [args.question] if args.question else CHECK_QUESTIONS

    total_cost_usd = 0.0
    for number, question in enumerate(questions, start=1):
        result = answer_user_question(query_runner, llm_client, question, schema_context, ASK_MAX_ROWS)
        print(f"\n=== {number}. {question}")
        print(f"Status: {result['status'].value}")
        if result["failure_reason"]:
            print(f"Reason: {result['failure_reason']}")
        if result["sql_query"]:
            print(f"SQL:\n{result['sql_query']}")
        if result["sql_assumption"]:
            print(f"Assumption: {result['sql_assumption']}")
        if result["result_rows"] is not None:
            print(f"Rows ({len(result['result_rows'])}): {result['result_rows'][:10]}")
            print(f"Scanned: {result['bytes_scanned']:,} bytes, cost ${result['cost_usd']:.6f}")
            total_cost_usd += result["cost_usd"]
        if result["answer_text"]:
            print(f"Answer: {result['answer_text']}")
            print(f"How: {result['query_explanation']}")
    print(f"\nTotal Athena cost: ${total_cost_usd:.6f}")


if __name__ == "__main__":
    main()
