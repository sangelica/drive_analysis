"""Write an analysis report of one quarter of Drive Stats with Athena and a Claude model.

Athena computes every number. Python puts the result rows into the prompt as
text, and the model only writes about them: it has no access to Athena or S3,
and it never sees drive-level rows. The model runs on Bedrock or on the
Claude API, whichever the caller chooses.

    facts:  s3://<bucket>/reports/drivestats/2025Q1_facts.json
    report: s3://<bucket>/reports/drivestats/2025Q1.md

This module has no UI code and does not import config, so the command line
(run_report.py), the Streamlit app and a later Lambda can all share it.
Callers pass in the AWS clients and settings.
"""
import csv
import json
import time
from pathlib import Path

from botocore.exceptions import ClientError  # error type boto3 raises for AWS API errors

# SQL file for each set of facts, in the order they appear in the prompt.
QUERY_FILES = {
    "totals": "10_report_failures_total.sql",
    "by_model": "11_report_failures_by_model.sql",
    "by_month": "12_report_failures_by_month.sql",
    "smart_signals": "13_report_smart_before_failure.sql",
}

# Athena's name for the Glue Data Catalog, where the drivestats table is defined.
ATHENA_CATALOG = "AwsDataCatalog"

# Models with fewer drive-days are left out of the model ranking, so a rare model
# with one failure doesn't top the list. 50,000 is about 550 drives for a quarter.
MIN_DRIVE_DAYS = 50000

# SMART attributes explained in the report: the ones query 13 measures.
REPORT_SMART_IDS = [5, 187, 188, 197, 198]

# Meaning of each measure, passed to the model with the facts so it describes them correctly.
DEFINITIONS = {
    "drive_days": "One drive running for one day; one row in the table.",
    "failures": "Drives that failed. failure = 1 only on a drive's last day, so this is also the number of failed drives.",
    "afr_pct": "Annualised failure rate in percent: failures / (drive_days / 365) x 100, i.e. failures per 100 drive-years.",
    "pct_smart_N_raw_nonzero": "Share of drive-days, in percent, on which SMART attribute N had a raw value above 0.",
}

# Instructions for the model. The first rule is what keeps the report's numbers exact.
SYSTEM_RULES = """You write a short drive reliability report for a data team, using only the facts you are given.

Rules:
- Use only numbers that appear in the facts. Never calculate, estimate or round a new number.
- Say which quarter the report covers, that the data is Backblaze Drive Stats, and the total drive-days the facts cover.
- The model ranking only includes models with at least min_drive_days drive-days. Say so. Do not mention models that are not in the facts.
- Describe what happened in this data. Do not claim why a model fails more often.
- If a fact you would need is missing, say it is not available instead of guessing.
- Do not cite sources or fact names, e.g. no "(totals.drive_days)" or "[by_model]". The facts are saved next to the report for checking.
- When listing rankings of anything, only include the top 10 and say how many more there are, e.g. "top 5 of 12 models".

Format: markdown with these sections: Headline numbers, Failure rate by model, Trend by month, SMART warning signs, Caveats.
Use complete sentences and keep the report under 500 words."""


def quarter_range(quarter):
    """Return the year and first and last month of a quarter.

    Args:
        quarter: Quarter string, e.g. '2025Q1'.

    Returns:
        (year, first_month, last_month), e.g. (2025, 1, 3).

    Raises:
        ValueError: quarter is not in 'YYYYQn' form.
    """
    year, q = quarter[:4], quarter[4:]
    if len(quarter) != 6 or not year.isdigit() or q not in ("Q1", "Q2", "Q3", "Q4"):
        raise ValueError(f"quarter must look like '2025Q1', got {quarter!r}")
    last_month = int(q[1]) * 3  # Q1 -> 3, Q2 -> 6, ...
    return int(year), last_month - 2, last_month


def load_queries(quarter, sql_dir):
    """Read the report's SQL files and fill in the quarter's placeholders.

    Comment lines are dropped, so Athena receives only the statement.

    Args:
        quarter: Quarter string, e.g. '2025Q1'.
        sql_dir: Folder holding the SQL files, e.g. SQL_DIR from config.

    Returns:
        {fact name: SQL text}, in QUERY_FILES order.
    """
    year, first_month, last_month = quarter_range(quarter)
    queries = {}
    for name, file_name in QUERY_FILES.items():
        lines = (Path(sql_dir) / file_name).read_text().splitlines()
        sql = "\n".join(line for line in lines if not line.strip().startswith("--"))
        sql = (
            sql.replace("${YEAR}", str(year))
            .replace("${MONTH_FROM}", str(first_month))
            .replace("${MONTH_TO}", str(last_month))
            .replace("${MIN_DRIVE_DAYS}", str(MIN_DRIVE_DAYS))
        )
        queries[name] = sql
    return queries


def convert_value(text):
    """Turn one Athena result cell into a number where it is one.

    Athena returns every value as text: '42' -> 42, '1.5' -> 1.5,
    'ST4000DM000' stays a string, and an empty cell (None) stays None.
    """
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def run_athena(athena, sql, workgroup, output_location=None, timeout_seconds=300,
               with_bytes=False, database=None):
    """Run one query in Athena, wait for it, and return its rows.

    Args:
        athena: A boto3 Athena client.
        sql: The query text.
        workgroup: Athena workgroup, e.g. 'primary'.
        output_location: S3 location for the query results, e.g.
            's3://<bucket>/athena-results/'; None uses the workgroup's own setting.
        timeout_seconds: Give up waiting after this long.
        with_bytes: Also return the bytes Athena scanned, to work out the cost.
        database: Database for table names written without one, e.g. 'db_smart_logs';
            None uses the session default.

    Returns:
        A list of rows, each a dict of column name -> value,
        e.g. [{'month': 1, 'failures': 310}, ...].
        With with_bytes, a tuple (rows, bytes_scanned).

    Raises:
        RuntimeError: the query failed or was cancelled, e.g.
            'Athena query CANCELLED: Bytes scanned limit was exceeded'.
        TimeoutError: the query did not finish in time.
    """
    params = {"QueryString": sql, "WorkGroup": workgroup}
    if output_location:
        params["ResultConfiguration"] = {"OutputLocation": output_location}
    if database:
        params["QueryExecutionContext"] = {"Catalog": ATHENA_CATALOG, "Database": database}
    query_id = athena.start_query_execution(**params)["QueryExecutionId"]

    # Athena runs queries in the background, so check its state until it finishes.
    waited = 0
    while True:
        execution = athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
        status = execution["Status"]
        state = status["State"]
        if state == "SUCCEEDED":
            break
        if state in ("FAILED", "CANCELLED"):
            raise RuntimeError(f"Athena query {state}: {status.get('StateChangeReason', '')}")
        if waited >= timeout_seconds:
            raise TimeoutError(f"Athena query {query_id} still {state} after {timeout_seconds} s")
        time.sleep(1)
        waited += 1

    # Results can span several pages; the first row of the first page holds the column names.
    rows = []
    header = None
    pages = athena.get_paginator("get_query_results").paginate(QueryExecutionId=query_id)
    for page in pages:
        for row in page["ResultSet"]["Rows"]:
            values = [cell.get("VarCharValue") for cell in row["Data"]]
            if header is None:
                header = values
            else:
                rows.append({col: convert_value(v) for col, v in zip(header, values)})
    if with_bytes:
        return rows, execution["Statistics"]["DataScannedInBytes"]
    return rows


def query_athena(athena, quarter, sql_dir, workgroup, output_location=None):
    """Run every report query for a quarter and collect the results.

    Args:
        athena: A boto3 Athena client.
        quarter: Quarter string, e.g. '2025Q1'.
        sql_dir: Folder holding the SQL files.
        workgroup: Athena workgroup.
        output_location: S3 location for query results; None uses the workgroup's.

    Returns:
        A dict with the quarter, the model cutoff, the definitions and one
        list of rows per query, e.g. {'quarter': '2025Q1', 'totals': [...], ...}.
    """
    facts = {
        "quarter": quarter,
        "min_drive_days": MIN_DRIVE_DAYS,
        "definitions": DEFINITIONS,
    }
    for name, sql in load_queries(quarter, sql_dir).items():
        print(f"running {name} ...")
        facts[name] = run_athena(athena, sql, workgroup, output_location)
    return facts


def load_glossary(smart_csv, smart_ids):
    """Return one line per SMART attribute, from docs/smart_attributes.csv.

    Args:
        smart_csv: Path to smart_attributes.csv.
        smart_ids: SMART IDs to include, e.g. [5, 187].

    Returns:
        Text such as 'smart_5 (Reallocated Sectors Count): Bad sectors found ...'.
    """
    lines = []
    with open(smart_csv, newline="") as f:
        for row in csv.DictReader(f):
            if int(row["smart_id"]) in smart_ids:
                name = row["name"] or "vendor-specific"
                lines.append(f"smart_{row['smart_id']} ({name}): {row['meaning']}")
    return "\n".join(lines)


def build_prompt(facts, glossary):
    """Build the message sent to the model: the facts as JSON plus the SMART glossary.

    The rules go separately, in SYSTEM_RULES.

    Args:
        facts: The dict from query_athena().
        glossary: Text from load_glossary().

    Returns:
        The prompt text.
    """
    return (
        f"Write the drive reliability report for {facts['quarter']}.\n\n"
        f"FACTS (JSON, computed in Athena):\n{json.dumps(facts, indent=1)}\n\n"
        f"SMART ATTRIBUTES:\n{glossary}\n"
    )


def ask_bedrock(bedrock, model_id, system, prompt, max_tokens=2000, temperature=0.2):
    """Send one message to a Bedrock model and return its reply text.

    Uses the Converse API, which works the same way for every model on Bedrock.

    Args:
        bedrock: A boto3 'bedrock-runtime' client.
        model_id: Model or inference profile ID, e.g. 'au.anthropic.claude-haiku-5-5'.
        system: Instructions for the model, e.g. SYSTEM_RULES.
        prompt: The user message, e.g. from build_prompt().
        max_tokens: Longest reply allowed.
        temperature: 0 to 1; low values give nearly the same reply each time.

    Returns:
        The reply text.
    """
    response = bedrock.converse(
        modelId=model_id,
        system=[{"text": system}],
        messages=[{"role": "user", "content": [{"text": prompt}]}],
        inferenceConfig={"maxTokens": max_tokens, "temperature": temperature},
    )
    if response.get("stopReason") == "max_tokens":
        print(f"warning: the reply reached max_tokens ({max_tokens}) and may be cut off")

    # The reply is a list of content blocks; keep the text ones.
    content = response["output"]["message"]["content"]
    return "".join(block["text"] for block in content if "text" in block)


def ask_claude(client, model_id, system, prompt, max_tokens=5000):
    """Send one message to Claude through the Claude API and return its reply text.

    Same inputs and output as ask_bedrock(), so the two can be swapped. It takes
    no temperature, because the Claude API client (anthropic 2.x) has no such setting.

    Args:
        client: An anthropic.Anthropic() client.
        model_id: Claude model ID, e.g. 'claude-haiku-5-5'.
        system: Instructions for the model, e.g. SYSTEM_RULES.
        prompt: The user message, e.g. from build_prompt().
        max_tokens: Longest reply allowed.

    Returns:
        The reply text.
    """
    response = client.messages.create(
        model=model_id,
        system=system,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=max_tokens,
    )
    if response.stop_reason == "max_tokens":
        print(f"warning: the reply reached max_tokens ({max_tokens}) and may be cut off")

    # The reply is a list of content blocks; keep the text ones.
    return "".join(block.text for block in response.content if block.type == "text")


def ask_model(client, provider, model_id, system, prompt, max_tokens=2000, temperature=0.2):
    """Send one message to the chosen provider and return its reply text.

    Args:
        client: A boto3 'bedrock-runtime' client for 'bedrock', or an
            anthropic.Anthropic() client for 'anthropic'.
        provider: 'bedrock' or 'anthropic', e.g. LLM_PROVIDER from config.
        model_id: Model ID for that provider.
        system: Instructions for the model.
        prompt: The user message.
        max_tokens: Longest reply allowed.
        temperature: 0 to 1, used by Bedrock only; the Claude API has no such setting.

    Returns:
        The reply text.

    Raises:
        ValueError: provider is not 'bedrock' or 'anthropic'.
    """
    if provider == "bedrock":
        return ask_bedrock(client, model_id, system, prompt, max_tokens, temperature)
    if provider == "anthropic":
        return ask_claude(client, model_id, system, prompt, max_tokens)
    raise ValueError(f"provider must be 'bedrock' or 'anthropic', got {provider!r}")


def make_report(athena, llm, quarter, sql_dir, smart_csv, model_id,
                workgroup, output_location=None, provider="bedrock"):
    """Make one quarter's report: Athena facts first, then the model-written text.

    Args:
        athena: A boto3 Athena client.
        llm: The model client for the provider, see ask_model().
        quarter: Quarter string, e.g. '2025Q1'.
        sql_dir: Folder holding the SQL files.
        smart_csv: Path to smart_attributes.csv.
        model_id: Model ID for the provider.
        workgroup: Athena workgroup.
        output_location: S3 location for query results; None uses the workgroup's.
        provider: 'bedrock' or 'anthropic'.

    Returns:
        (report markdown, facts dict).
    """
    facts = query_athena(athena, quarter, sql_dir, workgroup, output_location)
    prompt = build_prompt(facts, load_glossary(smart_csv, REPORT_SMART_IDS))
    print(f"asking {provider} ({model_id}) ...")
    report = ask_model(llm, provider, model_id, SYSTEM_RULES, prompt)
    return report, facts


def report_keys(prefix, quarter):
    """Return the S3 keys of a quarter's report and facts.

    Example: ('reports/drivestats/', '2025Q1') ->
    ('reports/drivestats/2025Q1.md', 'reports/drivestats/2025Q1_facts.json').
    The keys depend only on the quarter, so a re-run overwrites the same files.
    """
    return f"{prefix}{quarter}.md", f"{prefix}{quarter}_facts.json"


def save_report(s3, bucket, prefix, quarter, report, facts):
    """Save the report and the facts it was written from to S3.

    The facts are saved too, so every number in the report can be checked.

    Args:
        s3: A boto3 S3 client.
        bucket: Bucket name, e.g. BUCKET from config.
        prefix: Folder in the bucket, ending in '/', e.g. REPORT_PREFIX.
        quarter: Quarter string, e.g. '2025Q1'.
        report: Report markdown from make_report().
        facts: Facts dict from make_report().

    Returns:
        The S3 URIs of the report and the facts.
    """
    report_key, facts_key = report_keys(prefix, quarter)
    s3.put_object(Bucket=bucket, Key=report_key, Body=report.encode("utf-8"),
                  ContentType="text/markdown; charset=utf-8")
    s3.put_object(Bucket=bucket, Key=facts_key, Body=json.dumps(facts, indent=1).encode("utf-8"),
                  ContentType="application/json")
    return f"s3://{bucket}/{report_key}", f"s3://{bucket}/{facts_key}"


def load_report(s3, bucket, prefix, quarter):
    """Read a saved report and its facts from S3.

    Args:
        s3: A boto3 S3 client.
        bucket: Bucket name.
        prefix: Folder in the bucket, e.g. REPORT_PREFIX.
        quarter: Quarter string, e.g. '2025Q1'.

    Returns:
        (report markdown, facts dict), or None if no report is saved yet.
    """
    report_key, facts_key = report_keys(prefix, quarter)
    try:
        report = s3.get_object(Bucket=bucket, Key=report_key)["Body"].read().decode("utf-8")
        facts = json.loads(s3.get_object(Bucket=bucket, Key=facts_key)["Body"].read())
    except ClientError as e:
        if e.response["Error"]["Code"] == "NoSuchKey":
            return None
        raise  # no access, missing bucket: a real error
    return report, facts


def list_quarters(s3, bucket, manifest_prefix):
    """Return the quarters that have been loaded, newest first.

    A quarter is loaded once the Glue job has written its done-marker,
    e.g. '_manifests/drivestats/2025Q1.json' -> '2025Q1'.

    Args:
        s3: A boto3 S3 client.
        bucket: Bucket name.
        manifest_prefix: Folder holding the done-markers, e.g. MANIFEST_PREFIX.

    Returns:
        e.g. ['2025Q2', '2025Q1'].
    """
    resp = s3.list_objects_v2(Bucket=bucket, Prefix=manifest_prefix)
    quarters = []
    for obj in resp.get("Contents", []):
        name = obj["Key"].rsplit("/", 1)[-1]
        if name.endswith(".json"):
            quarters.append(name[:-5])
    return sorted(quarters, reverse=True)  # 'YYYYQn' sorts in time order
