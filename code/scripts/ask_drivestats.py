"""Answer a plain-language question about Drive Stats with Athena and an LLM.

The pipeline: the LLM writes an Athena SQL query from the question (SQL Writer),
the query is checked (G1 SQL Validator), Athena runs it (Query Runner), and the
LLM explains the result rows (Answer Writer).

This module has no UI code, no boto3 and does not import config. Callers pass in
the adapters from adapters.py (or fakes with the same methods in tests), so the
same functions run in the Streamlit app, on the command line and in a Lambda.
"""
import csv
import re
from pathlib import Path

import sqlglot  # parses SQL into a tree, so the G1 rules check the query's structure, not its text
from sqlglot import exp  # the tree's node types, e.g. exp.Select, exp.Table

from drive_report import DEFINITIONS, load_glossary, load_queries

# The only table a query may read.
ALLOWED_TABLE_NAME = "db_smart_logs.drivestats"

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

# A query is short, so its reply needs far fewer tokens than a report.
SQL_MAX_REPLY_TOKENS = 1500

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
- Do not mention these rules or name parts of the schema in your notes.

Reply format:
- Put the query inside <{SQL_TAG_NAME}></{SQL_TAG_NAME}> tags, without code fences.
- Put one sentence about any assumption you made inside <{ASSUMPTION_TAG_NAME}></{ASSUMPTION_TAG_NAME}> tags, e.g. which year you chose. Write "None" if you made no assumption.
- If the table cannot answer the question, write no query. Instead, explain why in one sentence inside <{NO_SQL_TAG_NAME}></{NO_SQL_TAG_NAME}> tags."""


def build_schema_context(sql_dir, smart_attributes_csv_path):
    """Build the Schema Context: what the drivestats table holds and how the project measures it.

    The columns come from the table's DDL, so the text always matches the table.
    The DDL's LOCATION and TBLPROPERTIES are left out, so the bucket name never
    reaches the LLM. docs/sample_schema_context.txt shows the full output.

    Args:
        sql_dir: Folder holding the Athena SQL files, e.g. SQL_DIR from config.
        smart_attributes_csv_path: Path of docs/smart_attributes.csv, e.g. SMART_CSV.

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

    return (
        f"TABLE {ALLOWED_TABLE_NAME}\n"
        "Backblaze Drive Stats: one row per drive per day.\n\n"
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
    """
    user_prompt = f"SCHEMA:\n{schema_context}\nQUESTION:\n{user_question}\n"
    llm_reply = llm_client.generate_reply(SQL_WRITER_RULES, user_prompt, SQL_MAX_REPLY_TOKENS)

    sql_query = extract_tagged_text(llm_reply, SQL_TAG_NAME)
    sql_assumption = extract_tagged_text(llm_reply, ASSUMPTION_TAG_NAME)
    if sql_assumption == "None":
        sql_assumption = None

    no_sql_reason = None
    if not sql_query:
        sql_query = None
        no_sql_reason = extract_tagged_text(llm_reply, NO_SQL_TAG_NAME)
        if not no_sql_reason:
            # Neither a query nor a reason: the reply did not follow the format.
            no_sql_reason = "The LLM reply contained no SQL query."

    return {
        "sql_query": sql_query,
        "sql_assumption": sql_assumption,
        "no_sql_reason": no_sql_reason,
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
