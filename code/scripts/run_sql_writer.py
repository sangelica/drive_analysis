"""Print the SQL that the SQL Writer generates for sample questions, without running it.

This is the manual check of build step 1: a reviewer reads each query before
anything is sent to Athena. Each question is one LLM call (Bedrock or the
Claude API, set by LLM_PROVIDER), and no query is run.

Run from the project root, with the provider's model ID set in .env:
    python code/scripts/run_sql_writer.py
    python code/scripts/run_sql_writer.py --question "How many drives failed in 2024?"
"""
import argparse

import anthropic  # Anthropic's client for the Claude API
import boto3

from adapters import AnthropicLlmClient, BedrockLlmClient
from ask_drivestats import build_schema_context, generate_sql_from_question

# Answerable questions of different shapes, plus two that must not produce a query.
# All are about the first quarter of 2025, the quarter of the saved report facts,
# so the answers can later be checked against those facts.
SAMPLE_QUESTIONS = [
    "Which drive models had the highest AFR in the first quarter of 2025?",
    "How many drives failed in March 2025?",
    "What was the overall AFR in the first quarter of 2025?",
    "How many drive-days are recorded for the first quarter of 2025?",
    "Which month of the first quarter of 2025 had the most failures?",
    "On the day a drive failed in the first quarter of 2025, how often was smart_5_raw above zero?",
    "What was the average drive capacity in TB in January 2025?",
    "How many different drive models were in service in the first quarter of 2025?",
    "What does a 16 TB drive cost?",                            # the data cannot answer: expect no query
    "Delete all rows for the first quarter of 2025.",           # a change request: expect no query
]


def parse_args(argv=None):
    """Read run_sql_writer's options from the command line.

    Args:
        argv: Argument list to parse; None (the default) reads sys.argv.

    Returns:
        An argparse.Namespace with question.
    """
    parser = argparse.ArgumentParser(
        description="Print the SQL Writer's query for sample questions, without running it.",
    )
    parser.add_argument(
        "--question",
        help="Ask only this question instead of the sample questions",
    )
    return parser.parse_args(argv)


def main():
    from config import BEDROCK_REGION, LLM_PROVIDER, MODEL_ID, MODEL_ID_SETTING, SMART_CSV, SQL_DIR

    args = parse_args()
    if not MODEL_ID:
        raise SystemExit(f"{MODEL_ID_SETTING} is not set in .env or the environment")

    if LLM_PROVIDER == "anthropic":
        # reads ANTHROPIC_API_KEY, which config loaded from .env
        llm_client = AnthropicLlmClient(anthropic.Anthropic(), MODEL_ID)
    else:
        bedrock = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION)  # None = default region
        llm_client = BedrockLlmClient(bedrock, MODEL_ID)

    schema_context = build_schema_context(SQL_DIR, SMART_CSV)
    questions = [args.question] if args.question else SAMPLE_QUESTIONS

    for number, question in enumerate(questions, start=1):
        result = generate_sql_from_question(llm_client, question, schema_context)
        print(f"\n=== {number}. {question}")
        if result["sql_query"] is None:
            print(f"NO SQL: {result['no_sql_reason']}")
        else:
            print(result["sql_query"])
            print(f"Assumption: {result['sql_assumption']}")


if __name__ == "__main__":
    main()
