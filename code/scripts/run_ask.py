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

from ask_drivestats import answer_user_question
from ask_factory import build_ask_dependencies
from drive_report import add_costs
from run_sql_writer import SAMPLE_QUESTIONS

# The first three sample questions; their answers can be checked against
# data/sample_reports/2025Q1_facts.json.
CHECK_QUESTIONS = SAMPLE_QUESTIONS[:3]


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
    args = parse_args()
    # Builds the same clients as the question page; it stops when a setting is missing,
    # so the query never runs as your own IAM user.
    try:
        query_runner, llm_client, history_store, schema_context, max_result_rows = build_ask_dependencies()
    except ValueError as error:
        raise SystemExit(str(error))

    questions = [args.question] if args.question else CHECK_QUESTIONS

    question_costs = []
    for number, question in enumerate(questions, start=1):
        result = answer_user_question(query_runner, llm_client, question, schema_context, max_result_rows)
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
        if result["answer_text"]:
            print(f"Answer: {result['answer_text']}")
            print(f"How: {result['query_explanation']}")
        print(f"LLM tokens: SQL Writer {result['sql_writer_input_tokens']:,} in + "
              f"{result['sql_writer_output_tokens']:,} out", end="")
        if result["answer_writer_input_tokens"] is not None:
            print(f", Answer Writer {result['answer_writer_input_tokens']:,} in + "
                  f"{result['answer_writer_output_tokens']:,} out", end="")
        print()
        question_costs.append(result["total_cost_usd"])
    total_cost_usd = add_costs(question_costs)
    if total_cost_usd is None:
        print("\nTotal cost: unknown, because LLM_INPUT_PRICE_PER_MTOK or LLM_OUTPUT_PRICE_PER_MTOK is not set")
    else:
        print(f"\nTotal cost (Athena and LLM): ${total_cost_usd:.6f}")


if __name__ == "__main__":
    main()
