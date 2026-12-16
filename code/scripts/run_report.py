"""Make the written analysis report for one quarter and save it to S3.

Runs the report's Athena queries, has a Claude model (on Bedrock or the Claude
API, set by LLM_PROVIDER) write the report from their results, then saves the
report and the facts next to each other:

    s3://<bucket>/reports/drivestats/2025Q1.md
    s3://<bucket>/reports/drivestats/2025Q1_facts.json

Run from the project root, with the provider's model ID set in .env:
    python code/scripts/run_report.py --quarter 2025Q1
"""
import argparse

import anthropic  # Anthropic's client for the Claude API
import boto3

import drive_report


def parse_args(argv=None):
    """Read run_report's options from the command line.

    Args:
        argv: Argument list to parse; None (the default) reads sys.argv.

    Returns:
        An argparse.Namespace with quarter and no_save.
    """
    parser = argparse.ArgumentParser(
        description="Write a Bedrock analysis report for one quarter of Drive Stats.",
    )
    parser.add_argument(
        "--quarter", required=True,
        help="Quarter to report on, e.g. 2025Q1",
    )
    parser.add_argument(
        "--no-save", action="store_true",
        help="Print the report only; don't save it to S3",
    )
    args = parser.parse_args(argv)
    drive_report.quarter_range(args.quarter)  # fail early on a badly formed quarter
    return args


def format_cost(cost_usd):
    """A cost to six decimals, e.g. 0.0000477 -> '$0.000048'. None means a price is not set in .env."""
    return "price not set" if cost_usd is None else f"${cost_usd:.6f}"


def main():
    from config import (ATHENA_OUTPUT, ATHENA_PRICE_PER_TB, ATHENA_WORKGROUP, BEDROCK_REGION, BUCKET,
                        LLM_INPUT_PRICE_PER_MTOK, LLM_OUTPUT_PRICE_PER_MTOK, LLM_PROVIDER,
                        MODEL_ID, MODEL_ID_SETTING, REPORT_PREFIX, SMART_CSV, SQL_DIR)

    args = parse_args()
    if not MODEL_ID:
        raise SystemExit(f"{MODEL_ID_SETTING} is not set in .env or the environment")

    athena = boto3.client("athena")
    if LLM_PROVIDER == "anthropic":
        llm = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY, which config loaded from .env
    else:
        llm = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION)  # None = default region

    report, facts, run_cost = drive_report.make_report(
        athena, llm, args.quarter, SQL_DIR, SMART_CSV, MODEL_ID,
        ATHENA_WORKGROUP, ATHENA_OUTPUT, LLM_PROVIDER,
        ATHENA_PRICE_PER_TB, LLM_INPUT_PRICE_PER_MTOK, LLM_OUTPUT_PRICE_PER_MTOK,
    )
    print("\n" + report + "\n")
    # e.g. 'Cost: $0.001548 (Athena $0.000243, LLM 9,800 in + 650 out tokens $0.001305)'
    athena_total = drive_report.add_costs([query["cost_usd"] for query in run_cost["athena_queries"]])
    llm_call = run_cost["llm_call"]
    print(f"Cost: {format_cost(run_cost['total_cost_usd'])} (Athena {format_cost(athena_total)}, "
          f"LLM {llm_call['input_tokens']:,} in + {llm_call['output_tokens']:,} out tokens "
          f"{format_cost(llm_call['cost_usd'])})")

    if not args.no_save:
        s3 = boto3.client("s3")
        for uri in drive_report.save_report(s3, BUCKET, REPORT_PREFIX, args.quarter, report, facts, run_cost):
            print(f"saved {uri}")


if __name__ == "__main__":
    main()
