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


def main():
    from config import (ATHENA_OUTPUT, ATHENA_WORKGROUP, BEDROCK_REGION, BUCKET, LLM_PROVIDER,
                        MODEL_ID, MODEL_ID_SETTING, REPORT_PREFIX, SMART_CSV, SQL_DIR)

    args = parse_args()
    if not MODEL_ID:
        raise SystemExit(f"{MODEL_ID_SETTING} is not set in .env or the environment")

    athena = boto3.client("athena")
    if LLM_PROVIDER == "anthropic":
        llm = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY, which config loaded from .env
    else:
        llm = boto3.client("bedrock-runtime", region_name=BEDROCK_REGION)  # None = default region

    report, facts = drive_report.make_report(
        athena, llm, args.quarter, SQL_DIR, SMART_CSV, MODEL_ID,
        ATHENA_WORKGROUP, ATHENA_OUTPUT, LLM_PROVIDER,
    )
    print("\n" + report + "\n")

    if not args.no_save:
        s3 = boto3.client("s3")
        report_uri, facts_uri = drive_report.save_report(
            s3, BUCKET, REPORT_PREFIX, args.quarter, report, facts,
        )
        print(f"saved {report_uri}")
        print(f"saved {facts_uri}")


if __name__ == "__main__":
    main()
