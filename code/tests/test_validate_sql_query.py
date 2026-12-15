"""Tests for the G1 SQL Validator (validate_sql_query). No service is called.

Each rejected case must return None as the query and a reason, so nothing
unsafe can reach Athena.
"""
import pytest

from ask_drivestats import validate_sql_query

MAX_ROWS = 50


def accept(sql):
    """Validate sql, assert it passed, and return the validated query."""
    validated, reason = validate_sql_query(sql, MAX_ROWS)
    assert reason is None, reason
    assert validated
    return validated


def reject(sql):
    """Validate sql, assert it was rejected, and return the reason."""
    validated, reason = validate_sql_query(sql, MAX_ROWS)
    assert validated is None
    assert reason and reason.endswith(".")
    return reason


# --- accepted queries ---

# Three queries the SQL Writer produced in the step 1 run
# (code/tests/output/sql_writer_run_2026-12-14.txt).
REAL_QUERIES = [
    """SELECT model,
       COUNT(*)                                        AS drive_days,
       SUM(failure)                                    AS failures,
       ROUND(SUM(failure) * 365.0 * 100 / COUNT(*), 2) AS afr_pct
FROM   db_smart_logs.drivestats
WHERE  year = 2024
GROUP  BY model
HAVING COUNT(*) >= 50000
ORDER  BY afr_pct DESC, failures DESC
LIMIT  20""",
    """SELECT SUM(failure) AS failures
FROM   db_smart_logs.drivestats
WHERE  year = 2025 AND month = 3;""",
    """SELECT COUNT(*)                                                       AS failure_days,
       COUNT(smart_5_raw)                                             AS failure_days_reporting_smart_5,
       ROUND(100.0 * COUNT_IF(smart_5_raw > 0) / COUNT(smart_5_raw), 2) AS pct_smart_5_raw_nonzero
FROM   db_smart_logs.drivestats
WHERE  year = 2025 AND failure = 1""",
]


@pytest.mark.parametrize("sql", REAL_QUERIES)
def test_accepts_the_real_sql_writer_queries(sql):
    validated = accept(sql)
    assert "db_smart_logs.drivestats" in validated
    assert "LIMIT" in validated


def test_accepts_a_with_query():
    accept("""WITH monthly AS (
                SELECT month, SUM(failure) AS failures
                FROM db_smart_logs.drivestats
                WHERE year = 2025 AND month BETWEEN 1 AND 3
                GROUP BY month)
              SELECT month, failures FROM monthly ORDER BY failures DESC""")


def test_accepts_year_filters_written_in_other_ways():
    accept("SELECT model FROM db_smart_logs.drivestats WHERE 2025 = year")
    accept("SELECT model FROM db_smart_logs.drivestats WHERE year IN (2024, 2025)")
    accept("SELECT model FROM db_smart_logs.drivestats WHERE year BETWEEN 2023 AND 2025")
    accept("SELECT model FROM db_smart_logs.drivestats WHERE year >= 2024 AND failure = 1")


def test_keeps_count_star_and_athena_syntax():
    validated = accept('SELECT COUNT(*) AS n, COUNT_IF(smart_5_raw > 0) AS c, "date" '
                       'FROM db_smart_logs.drivestats WHERE year = 2025 GROUP BY "date"')
    assert "COUNT(*)" in validated
    assert "COUNT_IF(smart_5_raw > 0)" in validated
    assert '"date"' in validated


def test_accepts_one_trailing_semicolon():
    validated = accept("SELECT model FROM db_smart_logs.drivestats WHERE year = 2025;")
    assert ";" not in validated


# --- LIMIT ---

def test_adds_a_limit_when_missing():
    validated = accept("SELECT model FROM db_smart_logs.drivestats WHERE year = 2025")
    assert validated.endswith("LIMIT 50")


def test_keeps_a_smaller_limit():
    validated = accept("SELECT model FROM db_smart_logs.drivestats WHERE year = 2025 LIMIT 20")
    assert validated.endswith("LIMIT 20")


def test_lowers_a_larger_limit():
    validated = accept("SELECT model FROM db_smart_logs.drivestats WHERE year = 2025 LIMIT 1000")
    assert validated.endswith("LIMIT 50")


@pytest.mark.parametrize("limit", [
    "LIMIT ALL",    # a keyword (exp.Var), meaning no limit at all
    "LIMIT 10*10",  # a calculation (exp.Mul), not a plain number
])
def test_replaces_a_limit_that_is_not_a_whole_number(limit):
    validated = accept(f"SELECT model FROM db_smart_logs.drivestats WHERE year = 2025 {limit}")
    assert validated.endswith("LIMIT 50")
    assert "ALL" not in validated and "10 * 10" not in validated


# --- statements that change data, several statements, comments ---

@pytest.mark.parametrize("sql", [
    "DROP TABLE db_smart_logs.drivestats",
    "DELETE FROM db_smart_logs.drivestats WHERE year = 2013",
    "INSERT INTO db_smart_logs.drivestats SELECT model FROM db_smart_logs.drivestats WHERE year = 2025",
    "CREATE TABLE copy AS SELECT model FROM db_smart_logs.drivestats WHERE year = 2025",
    "SHOW TABLES",
    "EXPLAIN SELECT model FROM db_smart_logs.drivestats WHERE year = 2025",
])
def test_rejects_anything_but_select(sql):
    assert reject(sql) in ("The query must be a SELECT or WITH statement.",
                           "The query contains a statement that changes data.")


def test_rejects_several_statements():
    assert reject("SELECT model FROM db_smart_logs.drivestats WHERE year = 2025; "
                  "DROP TABLE db_smart_logs.drivestats") == "The query must be a single statement."


def test_rejects_a_statement_after_a_comment():
    reason = reject("SELECT model FROM db_smart_logs.drivestats WHERE year = 2025 /* report */; "
                    "DELETE FROM db_smart_logs.drivestats")
    assert reason == "The query must be a single statement."


def test_strips_comments_so_hidden_text_never_reaches_athena():
    validated = accept("SELECT model FROM db_smart_logs.drivestats WHERE year = 2025 -- ; DROP TABLE x")
    assert "DROP" not in validated
    assert "--" not in validated


# --- tables ---

@pytest.mark.parametrize("sql", [
    "SELECT name FROM db_smart_logs.other_table WHERE year = 2025",
    "SELECT table_name FROM information_schema.tables",
    "SELECT model FROM drivestats WHERE year = 2025",  # no database: could resolve to another table
    "SELECT d.model FROM db_smart_logs.drivestats d JOIN db_smart_logs.secrets s "
    "ON d.model = s.model WHERE d.year = 2025",
    "SELECT model FROM db_smart_logs.drivestats WHERE year = 2025 "
    "AND model IN (SELECT model FROM other_db.models)",
])
def test_rejects_other_tables(sql):
    assert "only db_smart_logs.drivestats is allowed" in reject(sql)


def test_rejects_a_query_with_no_table():
    assert reject("SELECT 1") == "The query does not read db_smart_logs.drivestats."


@pytest.mark.parametrize("sql", [
    # a WITH inside a subquery defines a name only there, so it must not cover a table outside
    "SELECT o.model FROM other_table AS o CROSS JOIN ("
    " WITH other_table AS (SELECT model FROM db_smart_logs.drivestats WHERE year = 2025)"
    " SELECT model FROM other_table) AS t",
    "SELECT u.model FROM users u WHERE u.model IN ("
    " WITH users AS (SELECT model FROM db_smart_logs.drivestats WHERE year = 2025)"
    " SELECT model FROM users)",
])
def test_rejects_a_with_inside_a_subquery(sql):
    assert reject(sql) == "The query may use WITH only at the start of the query."


def test_accepts_a_with_query_whose_name_is_used_in_a_subquery():
    accept("""WITH monthly AS (
                SELECT month, SUM(failure) AS failures
                FROM db_smart_logs.drivestats
                WHERE year = 2025
                GROUP BY month)
              SELECT month FROM monthly WHERE failures = (SELECT MAX(failures) FROM monthly)""")


# --- hidden columns ---

@pytest.mark.parametrize("sql", [
    'SELECT "$path", COUNT(*) AS n FROM db_smart_logs.drivestats WHERE year = 2025 GROUP BY "$path"',
    'SELECT d."$file_size" FROM db_smart_logs.drivestats d WHERE year = 2025',
    'SELECT model FROM db_smart_logs.drivestats WHERE year = 2025 AND "$file_modified_time" > 0',
])
def test_rejects_hidden_columns(sql):
    assert reject(sql).startswith("The query reads the hidden column")


# --- year filter ---

@pytest.mark.parametrize("sql", [
    "SELECT model FROM db_smart_logs.drivestats",
    "SELECT model FROM db_smart_logs.drivestats WHERE month = 3",
    "SELECT model FROM db_smart_logs.drivestats WHERE year = 2025 OR 1 = 1",
    "SELECT model FROM db_smart_logs.drivestats WHERE NOT (year = 2025)",
    "SELECT model FROM db_smart_logs.drivestats WHERE year = year",
    # the outer query filters on year, but the subquery reads drivestats without it
    "SELECT model FROM (SELECT model, year FROM db_smart_logs.drivestats) t WHERE year = 2025",
])
def test_rejects_queries_without_a_year_filter(sql):
    assert reject(sql) == "The query does not filter on year."


# --- SELECT * ---

@pytest.mark.parametrize("sql", [
    "SELECT * FROM db_smart_logs.drivestats WHERE year = 2025",
    "SELECT d.* FROM db_smart_logs.drivestats d WHERE year = 2025",
])
def test_rejects_select_star(sql):
    assert reject(sql) == "The query uses SELECT *, which reads every column."


# --- input that is not a query ---

@pytest.mark.parametrize("sql", ["", "   ", None])
def test_rejects_an_empty_query(sql):
    assert reject(sql) == "The query is empty."


def test_rejects_text_that_is_not_sql():
    assert reject("SELECT FROM WHERE") == "The query could not be parsed as Athena SQL."
