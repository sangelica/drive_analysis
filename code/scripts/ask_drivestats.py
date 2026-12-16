"""Answer a plain-language question about Drive Stats with Athena and an LLM.

The pipeline: the LLM writes an Athena SQL query from the question (SQL Writer),
the query is checked (G1 SQL Validator), Athena runs it (Query Runner), and the
LLM explains the result rows (Answer Writer).

This module has no UI code, no boto3 and does not import config. Callers pass in
the adapters from adapters.py (or fakes with the same methods in tests), so the
same functions run in the Streamlit app, on the command line and in a Lambda.
"""
import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import sqlglot  # parses SQL into a tree, so the G1 rules check the query's structure, not its text
from sqlglot import exp  # the tree's node types, e.g. exp.Select, exp.Table

from ask_types import ALLOWED_TABLE_NAME, AskStatus, AthenaQueryStoppedError
from drive_report import DEFINITIONS, MAX_REPLY_TOKENS, add_costs, load_glossary, load_queries, quarter_range

# sqlglot dialect for Athena SQL: Athena's query engine is built on Trino.
SQL_DIALECT = "trino"

# Statements that change data or run commands. G1 rejects a query that contains any of them.
FORBIDDEN_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Drop, exp.Create,
                   exp.Alter, exp.TruncateTable, exp.Grant, exp.Command)

# Comparisons that count as a year filter, e.g. year = 2025 or year BETWEEN 2023 AND 2025.
YEAR_FILTER_NODES = (exp.EQ, exp.In, exp.Between, exp.GT, exp.GTE, exp.LT, exp.LTE)

# Tags around the parts of the SQL Writer's reply, e.g. '<sql>SELECT ...</sql>'.
SQL_TAG_NAME = "sql"
ASSUMPTION_TAG_NAME = "assumption"
NO_SQL_TAG_NAME = "no_sql"

# The table's DDL, read for its columns and their comments.
DDL_FILE = "07_create_drivestats.sql"

# The report's queries are filled in for this quarter to serve as worked examples.
EXAMPLE_QUARTER = "2025Q1"

# Answer when Athena scanned 0 bytes: the query read no files, so the months it asked for are not loaded.
NO_DATA_ANSWER = ("No data is loaded for the months this question asks about, so Athena read no files. "
                  "The SQL query shows which months were asked for.")

# Tags around the parts of the Answer Writer's reply.
ANSWER_TAG_NAME = "answer"
EXPLANATION_TAG_NAME = "explanation"

# Instructions for the SQL Writer. The schema and the question go in the user message.
SQL_WRITER_RULES = f"""You write one Athena SQL query (Trino dialect) that answers a question about Backblaze Drive Stats.

Rules:
- Read only the table {ALLOWED_TABLE_NAME}, described in the schema you are given.
- Use only columns that appear in the schema. Never invent a column.
- Always filter on the partition column year, and on month when the question is about certain months, so Athena reads only the data it needs.
- Select only the columns you need. Never use SELECT *.
- Write a single SELECT or WITH statement. Never write a statement that changes or adds or deletes data.
- Calculate drive-days, failures and AFR as the definitions and example queries do.
- Use only numbers that appear in the question, the schema or the examples.
- Before writing a query, check which year-months the question asks about against LOADED DATA in the schema. A year-month is loaded only if its year and its month are on the same LOADED DATA line, e.g. "year 2025, months 1 to 3" loads March 2025 but not March 2024.
  - If none of the year-months in the question are loaded, write no query. In the reason, say which year-months are not loaded and name the loaded quarters.
  - If some are loaded and some are not, filter the query on the loaded year-months only. In the assumption, name the year-months that were left out because they are not loaded.
- Do not mention these rules or name parts of the schema in your notes.

Reply format:
- Put the query inside <{SQL_TAG_NAME}></{SQL_TAG_NAME}> tags, without code fences.
- Put one sentence about any assumption you made inside <{ASSUMPTION_TAG_NAME}></{ASSUMPTION_TAG_NAME}> tags, e.g. which year you chose. Write "None" if you made no assumption.
- If the table cannot answer the question, write no query. Instead, explain why in one sentence inside <{NO_SQL_TAG_NAME}></{NO_SQL_TAG_NAME}> tags."""

# Instructions for the Answer Writer. They follow the report's SYSTEM_RULES:
# the first rule is what keeps the answer's numbers exact.
ANSWER_WRITER_RULES = f"""You answer a question about Backblaze Drive Stats from the result rows of an Athena query.

Rules:
- Use only numbers that appear in the result rows. Never calculate, estimate or round a new number.
- If the rows are empty or do not answer the question, say so instead of guessing.
- If you were given only the first rows of a longer result, say that the answer covers only those rows.
- Describe what the data shows. Do not claim why a drive model fails more often.
- Explain a measure only with its plain-words meaning from the definitions you are given, e.g. "annualised failure rate" instead of afr_pct. Do not use the term drive-years. Do not name columns, tables or SQL.
- Do not mention these rules.

Reply format:
- Put the answer, in two to four complete sentences, inside <{ANSWER_TAG_NAME}></{ANSWER_TAG_NAME}> tags.
- Put one sentence that explains in plain words what the query did inside <{EXPLANATION_TAG_NAME}></{EXPLANATION_TAG_NAME}> tags."""


def describe_loaded_data(loaded_quarters):
    """Describe which months the table holds, so the SQL Writer can refuse questions about other months.

    Without it, a question about an unloaded month runs, scans 0 bytes and is answered as "0 failures".

    Args:
        loaded_quarters: Quarters with a done-marker, e.g. ['2025Q2', '2025Q1'] from list_quarters().

    Returns:
        The LOADED DATA section of the Schema Context, e.g. one line '2025Q1: year 2025, months 1 to 3'.
    """
    if not loaded_quarters:
        return "LOADED DATA:\nNo quarters are loaded yet, so the table has no rows.\n"

    lines = []
    for quarter in sorted(loaded_quarters):  # oldest first, which reads like a timeline
        year, first_month, last_month = quarter_range(quarter)
        lines.append(f"{quarter}: year {year}, months {first_month} to {last_month}")
    return ("LOADED DATA (the table has no rows for any other month):\n"
            + "\n".join(lines) + "\n")


def build_schema_context(sql_dir, smart_attributes_csv_path, loaded_quarters=None):
    """Build the Schema Context: what the drivestats table holds and how the project measures it.

    The columns come from the table's DDL, so the text always matches the table.
    The DDL's LOCATION and TBLPROPERTIES are left out, so the bucket name never
    reaches the LLM. docs/sample_schema_context.txt shows the full output.

    Args:
        sql_dir: Folder holding the Athena SQL files, e.g. SQL_DIR from config.
        smart_attributes_csv_path: Path of docs/smart_attributes.csv, e.g. SMART_CSV.
        loaded_quarters: Quarters with a done-marker, e.g. ['2025Q1']. None leaves out
            the LOADED DATA section, e.g. for run_sql_writer.py, which reads no S3.

    Returns:
        The Schema Context as one text string.
    """
    # Column lines are indented and carry a COMMENT, e.g.
    # "  model   STRING  COMMENT 'Drive model as reported by the drive',"
    core_columns = []
    smart_ids = []
    for line in (Path(sql_dir) / DDL_FILE).read_text().splitlines():
        if not (line.startswith("  ") and " COMMENT " in line):
            continue  # CREATE, PARTITIONED BY, LOCATION, TBLPROPERTIES ...
        column = line.split()[0].strip("`")
        if column.startswith("smart_"):
            if column.endswith("_raw"):
                smart_ids.append(int(column.split("_")[1]))  # 'smart_5_raw' -> 5
        else:
            core_columns.append(line.strip().rstrip(","))

    # Attributes with no name in the glossary have no known meaning, e.g. smart_15.
    # They are listed together on one line instead of one line each, to keep the prompt short.
    unnamed_ids = []
    with open(smart_attributes_csv_path, newline="") as f:
        for row in csv.DictReader(f):
            if not row["name"] and int(row["smart_id"]) in smart_ids:
                unnamed_ids.append(int(row["smart_id"]))
    named_ids = [smart_id for smart_id in smart_ids if smart_id not in unnamed_ids]

    # One line per named SMART attribute instead of two DDL lines, which halves the prompt.
    glossary = load_glossary(smart_attributes_csv_path, named_ids)
    unnamed_columns = ", ".join(f"smart_{smart_id}" for smart_id in unnamed_ids)
    definitions = "\n".join(f"- {name}: {meaning}" for name, meaning in DEFINITIONS.items())
    examples = "\n\n".join(
        f"-- {name}\n{sql}" for name, sql in load_queries(EXAMPLE_QUARTER, sql_dir).items()
    )

    loaded_data = ""
    if loaded_quarters is not None:
        loaded_data = describe_loaded_data(loaded_quarters) + "\n"

    return (
        f"TABLE {ALLOWED_TABLE_NAME}\n"
        "Backblaze Drive Stats: one row per drive per day.\n\n"
        f"{loaded_data}"
        "PARTITION COLUMNS (filter on these so Athena reads less data):\n"
        "year INT, e.g. 2025\n"
        "month INT, 1 to 12\n\n"
        "CORE COLUMNS:\n" + "\n".join(core_columns) + "\n\n"
        "SMART COLUMNS: each SMART attribute N below has two DOUBLE columns, "
        "smart_N_raw and smart_N_normalized. NULL means the drive does not report it.\n"
        f"{glossary}\n"
        f"Vendor-specific attributes with no known meaning: {unnamed_columns}. "
        "Use them only when the question names them.\n\n"
        f"DEFINITIONS:\n{definitions}\n\n"
        f"EXAMPLE QUERIES (for {EXAMPLE_QUARTER}):\n{examples}\n"
    )


def extract_tagged_text(llm_reply, tag_name):
    """Return the text between an opening tag and its closing tag.

    Example: ('<sql> SELECT 1 </sql>', 'sql') -> 'SELECT 1'.

    Args:
        llm_reply: An LLM reply.
        tag_name: Tag name, e.g. SQL_TAG_NAME.

    Returns:
        The text inside the first such tag with spaces trimmed, or None if the tag is missing.
    """
    # DOTALL lets '.' match newlines, since a query spans several lines.
    match = re.search(f"<{tag_name}>(.*?)</{tag_name}>", llm_reply, re.DOTALL)
    if match is None:
        return None
    return match.group(1).strip()


def generate_sql_from_question(llm_client, user_question, schema_context):
    """SQL Writer: ask the LLM for one Athena SQL query that answers the question.

    Args:
        llm_client: A BedrockLlmClient or AnthropicLlmClient, or a fake with a
            generate_reply(system_prompt, user_prompt, max_reply_tokens) method.
        user_question: The question the user typed.
        schema_context: Text from build_schema_context().

    Returns:
        A dict with:
            sql_query: The query, or None when no query was written.
            sql_assumption: One sentence about any assumption, or None.
            no_sql_reason: Why no query was written, or None when there is a query.
            input_tokens, output_tokens: Tokens the LLM call used.
            llm_cost_usd: What the LLM call cost, or None when the LLM prices are not set.
    """
    user_prompt = f"SCHEMA:\n{schema_context}\nQUESTION:\n{user_question}\n"
    llm_reply = llm_client.generate_reply(SQL_WRITER_RULES, user_prompt, MAX_REPLY_TOKENS)

    sql_query = extract_tagged_text(llm_reply.text, SQL_TAG_NAME)
    sql_assumption = extract_tagged_text(llm_reply.text, ASSUMPTION_TAG_NAME)
    if sql_assumption == "None":
        sql_assumption = None

    no_sql_reason = None
    if not sql_query:
        sql_query = None
        no_sql_reason = extract_tagged_text(llm_reply.text, NO_SQL_TAG_NAME)
        if not no_sql_reason:
            # Neither a query nor a reason: the reply did not follow the format.
            no_sql_reason = "The LLM reply contained no SQL query."

    return {
        "sql_query": sql_query,
        "sql_assumption": sql_assumption,
        "no_sql_reason": no_sql_reason,
        "input_tokens": llm_reply.input_tokens,
        "output_tokens": llm_reply.output_tokens,
        "llm_cost_usd": llm_reply.cost_usd,
    }


def is_allowed_table(table):
    """Return True if a table in the query is db_smart_logs.drivestats.

    Args:
        table: An exp.Table node, e.g. from 'FROM db_smart_logs.drivestats'.

    Returns:
        True for db_smart_logs.drivestats, optionally with the AwsDataCatalog catalog.
    """
    allowed_db, allowed_name = ALLOWED_TABLE_NAME.split(".")
    return (table.catalog.lower() in ("", "awsdatacatalog")
            and table.db.lower() == allowed_db
            and table.name.lower() == allowed_name)


def has_year_filter(where):
    """Return True if a WHERE clause limits the partition column year to given values.

    The comparison must not sit under OR or NOT, because 'year = 2025 OR 1 = 1'
    still reads every year.

    Args:
        where: An exp.Where node, or None when the SELECT has no WHERE.

    Returns:
        True for e.g. 'year = 2025', '2025 = year', 'year IN (2024, 2025)',
        'year BETWEEN 2023 AND 2025' or 'year >= 2024'.
    """
    if where is None:
        return False
    for node in where.find_all(*YEAR_FILTER_NODES):
        if isinstance(node, (exp.In, exp.Between)):
            sides = [node.this]
        else:
            sides = [node.left, node.right]  # year can be on either side of =, <, >= ...
        if not any(isinstance(side, exp.Column) and side.name.lower() == "year" for side in sides):
            continue
        if node.find(exp.Literal) is None:
            continue  # e.g. 'year = year' compares the column with itself

        # Walk up to the WHERE: an OR or NOT on the way means the filter can be bypassed.
        parent = node.parent
        while parent is not where and not isinstance(parent, (exp.Or, exp.Not)):
            parent = parent.parent
        if parent is where:
            return True
    return False


def validate_sql_query(sql_query, max_result_rows):
    """G1 SQL Validator: check a query before Athena receives it.

    The query must be a single SELECT or WITH statement, read only
    db_smart_logs.drivestats, filter on year and not use SELECT *. The query is
    parsed with sqlglot rather than checked as text, because text checks can be
    fooled by comments and nested queries. The validated query is rebuilt from the
    parsed tree without comments, so Athena runs exactly what was checked.

    Args:
        sql_query: The query from generate_sql_from_question().
        max_result_rows: LIMIT added when the query has none, or when its LIMIT is
            higher, e.g. ASK_MAX_ROWS (50).

    Returns:
        (validated_sql_query, rejection_reason): the query with its LIMIT and None
        when it passes, or None and the broken rule when it is rejected, e.g.
        (None, 'The query does not filter on year.').
    """
    if not sql_query or not sql_query.strip():
        return None, "The query is empty."
    try:
        statements = sqlglot.parse(sql_query, read=SQL_DIALECT)
    except sqlglot.errors.ParseError:
        return None, "The query could not be parsed as Athena SQL."

    # A trailing semicolon is fine; a second statement is not.
    statements = [statement for statement in statements if statement is not None]
    if len(statements) != 1:
        return None, "The query must be a single statement."
    query = statements[0]

    # SELECT, WITH ... SELECT, and UNION / INTERSECT / EXCEPT of SELECTs only.
    if not isinstance(query, (exp.Select, exp.SetOperation)):
        return None, "The query must be a SELECT or WITH statement."
    if query.find(*FORBIDDEN_NODES) is not None:
        return None, "The query contains a statement that changes data."

    # A WITH inside a subquery defines its names only inside that subquery, so a
    # table outside it with the same name would be a real table. Allowing WITH only
    # at the start keeps every CTE name valid for the whole query.
    for with_clause in query.find_all(exp.With):
        if with_clause.parent is not query:
            return None, "The query may use WITH only at the start of the query."

    # Every table must be drivestats, or a CTE defined in the query itself.
    # CTE is "Common Table Expression", e.g. WITH cte AS (SELECT ...). cte is temporary table
    # defined in the query itself, so it is allowed even though it is not drivestats.
    cte_names = {cte.alias_or_name.lower() for cte in query.find_all(exp.CTE)}
    drivestats_tables = []
    for table in query.find_all(exp.Table):
        if not table.db and table.name.lower() in cte_names:
            # skip CTE because real table will be checked below; e.g.
            # WITH cte AS (SELECT ... FROM drivestats).. drivestats is the real table to check.
            continue
        if not is_allowed_table(table):
            return None, f"The query reads {table.sql(dialect=SQL_DIALECT)}, but only {ALLOWED_TABLE_NAME} is allowed."
        drivestats_tables.append(table)
    if not drivestats_tables:
        return None, f"The query does not read {ALLOWED_TABLE_NAME}."

    # Each SELECT that reads drivestats must filter on year in its own WHERE.
    for table in drivestats_tables:
        select = table.find_ancestor(exp.Select)
        if select is None or not has_year_filter(select.args.get("where")):
            return None, "The query does not filter on year."

    # Athena's hidden columns, e.g. "$path", describe the S3 files, not the drives,
    # and "$path" holds the bucket name.
    for column in query.find_all(exp.Column):
        if column.name.startswith("$"):
            return None, f"The query reads the hidden column {column.name}, which is not allowed."

    # SELECT * reads every column; COUNT(*) is fine, because it reads no column.
    for select in query.find_all(exp.Select):
        for column in select.expressions:
            if isinstance(column, exp.Star) or (isinstance(column, exp.Column) and isinstance(column.this, exp.Star)):
                return None, "The query uses SELECT *, which reads every column."

    # Add a LIMIT, or lower one above max_result_rows, e.g. LIMIT 1000 -> LIMIT 50.
    limit = query.args.get("limit")
    current_limit = None
    if limit is not None and isinstance(limit.expression, exp.Literal) and limit.expression.is_int:
        current_limit = int(limit.expression.name)
    if current_limit is None or current_limit > max_result_rows:
        query = query.limit(max_result_rows)

    return query.sql(dialect=SQL_DIALECT, pretty=True, comments=False), None


def generate_answer_from_rows(llm_client, user_question, sql_query, result_rows, max_result_rows):
    """Answer Writer: ask the LLM to answer the question from the query's result rows.

    Args:
        llm_client: An LLM client adapter, or a fake with a generate_reply() method.
        user_question: The question the user typed.
        sql_query: The query that ran, so the LLM knows what the rows mean.
        result_rows: Rows from the Query Runner, each a dict of column name -> value.
        max_result_rows: Most rows sent to the LLM, e.g. ASK_MAX_ROWS (50).

    Returns:
        A dict with:
            answer_text: The answer in plain language.
            query_explanation: One sentence about what the query did, or None.
            input_tokens, output_tokens: Tokens the LLM call used.
            llm_cost_usd: What the LLM call cost, or None when the LLM prices are not set.
    """
    rows_sent = result_rows[:max_result_rows]
    # One row per line, e.g. '{"month": 3, "failures": 400}'.
    rows_text = "\n".join(json.dumps(row) for row in rows_sent)
    if len(rows_sent) < len(result_rows):
        rows_note = f"These are the first {len(rows_sent)} of {len(result_rows)} rows."
    else:
        rows_note = f"These are all {len(result_rows)} rows."
    definitions = "\n".join(f"- {name}: {meaning}" for name, meaning in DEFINITIONS.items())

    user_prompt = (
        f"QUESTION:\n{user_question}\n\n"
        f"SQL QUERY THAT RAN:\n{sql_query}\n\n"
        f"RESULT ROWS (JSON, one row per line). {rows_note}\n{rows_text}\n\n"
        f"DEFINITIONS:\n{definitions}\n"
    )
    llm_reply = llm_client.generate_reply(ANSWER_WRITER_RULES, user_prompt, MAX_REPLY_TOKENS)

    answer_text = extract_tagged_text(llm_reply.text, ANSWER_TAG_NAME)
    if not answer_text:
        answer_text = "The LLM reply contained no answer."
    return {
        "answer_text": answer_text,
        "query_explanation": extract_tagged_text(llm_reply.text, EXPLANATION_TAG_NAME),
        "input_tokens": llm_reply.input_tokens,
        "output_tokens": llm_reply.output_tokens,
        "llm_cost_usd": llm_reply.cost_usd,
    }


def answer_user_question(query_runner, llm_client, user_question, schema_context, max_result_rows):
    """Run one question through the whole pipeline and record how it ended and what it cost.

    The steps run in order: SQL Writer, G1 SQL Validator, Query Runner, Answer
    Writer. The run stops at the first step that cannot continue, sets the status
    and the reason, and leaves the keys of the later steps as None, so the Results
    View can always show what happened.

    Args:
        query_runner: An AthenaQueryRunner, or a fake with a run_query(sql_query) method.
        llm_client: An LLM client adapter, or a fake with generate_reply(), model_id and provider.
        user_question: The question the user typed.
        schema_context: Text from build_schema_context().
        max_result_rows: LIMIT added by G1 and the most rows sent to the LLM, e.g. ASK_MAX_ROWS.

    Returns:
        ask_result: a dict with user_question, asked_at_utc (e.g. '2026-12-15T14:03:22Z'),
        status (an AskStatus), failure_reason, sql_query, sql_assumption, result_rows,
        bytes_scanned, cost_usd (the Athena query's cost), answer_text, query_explanation,
        llm_model_id, llm_provider, the tokens and cost of each LLM call
        (sql_writer_input_tokens, sql_writer_output_tokens, sql_writer_cost_usd and the same
        for answer_writer) and total_cost_usd.
        sql_query is the query that ran, or the query as written when G1 rejected it.
        The keys of a step that did not run are None.
    """
    ask_result = {
        "user_question": user_question,
        "asked_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": None,
        "failure_reason": None,
        "sql_query": None,
        "sql_assumption": None,
        "result_rows": None,
        "bytes_scanned": None,
        "cost_usd": None,
        "answer_text": None,
        "query_explanation": None,
        "llm_model_id": llm_client.model_id,
        "llm_provider": llm_client.provider,
        "sql_writer_input_tokens": None,
        "sql_writer_output_tokens": None,
        "sql_writer_cost_usd": None,
        "answer_writer_input_tokens": None,
        "answer_writer_output_tokens": None,
        "answer_writer_cost_usd": None,
        "total_cost_usd": None,
    }
    run_pipeline_steps(ask_result, query_runner, llm_client, user_question, schema_context, max_result_rows)

    # The total adds the steps that ran; an LLM cost of None (prices not set) makes the total None too.
    step_costs = [ask_result["sql_writer_cost_usd"]]
    if ask_result["bytes_scanned"] is not None:
        step_costs.append(ask_result["cost_usd"])
    if ask_result["answer_writer_input_tokens"] is not None:
        step_costs.append(ask_result["answer_writer_cost_usd"])
    ask_result["total_cost_usd"] = add_costs(step_costs)
    return ask_result


def run_pipeline_steps(ask_result, query_runner, llm_client, user_question, schema_context, max_result_rows):
    """Run the steps in order and fill in ask_result, stopping at the first step that cannot continue.

    Args:
        ask_result: The dict answer_user_question() started; it is filled in here.
        The other arguments are as for answer_user_question().
    """
    # 1. SQL Writer
    sql_result = generate_sql_from_question(llm_client, user_question, schema_context)
    ask_result["sql_writer_input_tokens"] = sql_result["input_tokens"]
    ask_result["sql_writer_output_tokens"] = sql_result["output_tokens"]
    ask_result["sql_writer_cost_usd"] = sql_result["llm_cost_usd"]
    ask_result["sql_assumption"] = sql_result["sql_assumption"]
    if sql_result["sql_query"] is None:
        ask_result["status"] = AskStatus.NO_SQL
        ask_result["failure_reason"] = sql_result["no_sql_reason"]
        return
    ask_result["sql_query"] = sql_result["sql_query"]

    # 2. G1 SQL Validator
    validated_sql_query, rejection_reason = validate_sql_query(sql_result["sql_query"], max_result_rows)
    if validated_sql_query is None:
        ask_result["status"] = AskStatus.REJECTED
        ask_result["failure_reason"] = rejection_reason
        return
    ask_result["sql_query"] = validated_sql_query

    # 3. Query Runner
    try:
        query_result = query_runner.run_query(validated_sql_query)
    except AthenaQueryStoppedError as error:
        ask_result["status"] = AskStatus.STOPPED
        ask_result["failure_reason"] = str(error)
        return
    except (RuntimeError, TimeoutError) as error:
        ask_result["status"] = AskStatus.FAILED
        ask_result["failure_reason"] = str(error)
        return
    ask_result["result_rows"] = query_result.result_rows
    ask_result["bytes_scanned"] = query_result.bytes_scanned
    ask_result["cost_usd"] = query_result.cost_usd

    # Backstop for the SQL Writer's LOADED DATA rule: a query on unloaded months reads no files,
    # and its rows (e.g. a count of 0) would be answered as if they were real, so the Answer Writer is skipped.
    if query_result.bytes_scanned == 0:
        ask_result["status"] = AskStatus.NO_DATA
        ask_result["failure_reason"] = NO_DATA_ANSWER
        ask_result["answer_text"] = NO_DATA_ANSWER
        return

    # 4. Answer Writer
    answer = generate_answer_from_rows(llm_client, user_question, validated_sql_query,
                                       query_result.result_rows, max_result_rows)
    ask_result["answer_text"] = answer["answer_text"]
    ask_result["query_explanation"] = answer["query_explanation"]
    ask_result["answer_writer_input_tokens"] = answer["input_tokens"]
    ask_result["answer_writer_output_tokens"] = answer["output_tokens"]
    ask_result["answer_writer_cost_usd"] = answer["llm_cost_usd"]
    ask_result["status"] = AskStatus.OK
