"""Tests for the step 1 pipeline functions: Schema Context, tag extraction and SQL Writer.

The SQL Writer is tested with a fake LLM client that returns a canned reply.
"""
from ask_drivestats import (SQL_WRITER_RULES, build_schema_context, describe_loaded_data,
                            extract_tagged_text, generate_sql_from_question)
from ask_types import LlmReply
from drive_report import MAX_REPLY_TOKENS


class FakeLlmClient:
    """Has the same generate_reply() method as the real LLM clients; returns a canned reply."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def generate_reply(self, system_prompt, user_prompt, max_reply_tokens):
        self.calls.append((system_prompt, user_prompt, max_reply_tokens))
        return LlmReply(text=self.reply, input_tokens=1000, output_tokens=200, cost_usd=0.0002)


# --- build_schema_context, on the real DDL, glossary and report queries ---

def test_schema_context_describes_the_table(sql_dir, smart_csv):
    text = build_schema_context(sql_dir, smart_csv)

    assert "db_smart_logs.drivestats" in text
    assert "year INT" in text and "month INT" in text
    assert "capacity_bytes" in text
    assert "smart_5 (Reallocated Sectors Count)" in text
    assert "afr_pct" in text                # the AFR definition
    assert "COUNT_IF(smart_5_raw > 0)" in text  # an example query


def test_schema_context_never_contains_the_bucket(sql_dir, smart_csv):
    text = build_schema_context(sql_dir, smart_csv)

    assert "LOCATION" not in text
    assert "TBLPROPERTIES" not in text
    assert "s3://" not in text
    assert "${" not in text  # every placeholder in the examples is filled in


def test_schema_context_lists_each_smart_attribute_once(sql_dir, smart_csv):
    text = build_schema_context(sql_dir, smart_csv)

    assert text.count("smart_5 (") == 1
    assert "smart_5_normalized" not in text  # the column pair is explained once, not listed


def test_schema_context_lists_unknown_smart_attributes_on_one_line(sql_dir, smart_csv):
    text = build_schema_context(sql_dir, smart_csv)

    assert "smart_15 (" not in text  # no line of its own
    assert "vendor-specific or unknown" not in text
    unknown_line = [line for line in text.splitlines() if line.startswith("Vendor-specific")][0]
    assert "smart_15, smart_16" in unknown_line
    assert "smart_255" in unknown_line


def test_schema_context_lists_the_loaded_quarters(sql_dir, smart_csv):
    text = build_schema_context(sql_dir, smart_csv, loaded_quarters=["2025Q1"])

    assert "LOADED DATA" in text
    assert "2025Q1: year 2025, months 1 to 3" in text


def test_schema_context_without_loaded_quarters_has_no_loaded_data_section(sql_dir, smart_csv):
    text = build_schema_context(sql_dir, smart_csv)

    assert "LOADED DATA" not in text


# --- describe_loaded_data ---

def test_describe_loaded_data_lists_quarters_oldest_first():
    text = describe_loaded_data(["2025Q2", "2025Q1"])  # list_quarters returns newest first

    assert text.index("2025Q1: year 2025, months 1 to 3") < text.index("2025Q2: year 2025, months 4 to 6")
    assert "no rows for any other month" in text


def test_describe_loaded_data_says_when_nothing_is_loaded():
    text = describe_loaded_data([])

    assert "No quarters are loaded yet" in text


def test_sql_writer_rules_refuse_questions_about_months_that_are_not_loaded():
    assert "LOADED DATA" in SQL_WRITER_RULES
    assert "write no query" in SQL_WRITER_RULES


# --- extract_tagged_text ---

def test_extract_tagged_text_trims_the_text():
    assert extract_tagged_text("before <sql>\n SELECT 1 \n</sql> after", "sql") == "SELECT 1"


def test_extract_tagged_text_keeps_a_multi_line_query():
    reply = "<sql>SELECT model\nFROM db_smart_logs.drivestats</sql>"
    assert extract_tagged_text(reply, "sql") == "SELECT model\nFROM db_smart_logs.drivestats"


def test_extract_tagged_text_returns_none_when_the_tag_is_missing():
    assert extract_tagged_text("no tags here", "sql") is None
    assert extract_tagged_text("<sql>SELECT 1", "sql") is None  # no closing tag


# --- generate_sql_from_question ---

def test_sql_writer_returns_the_query_and_the_assumption():
    llm = FakeLlmClient(
        "<sql>SELECT COUNT(*) FROM db_smart_logs.drivestats WHERE year = 2025</sql>\n"
        "<assumption>I assumed that last year means 2025.</assumption>"
    )

    result = generate_sql_from_question(llm, "How many drive-days last year?", "SCHEMA TEXT")

    assert result == {
        "sql_query": "SELECT COUNT(*) FROM db_smart_logs.drivestats WHERE year = 2025",
        "sql_assumption": "I assumed that last year means 2025.",
        "no_sql_reason": None,
        "input_tokens": 1000,
        "output_tokens": 200,
        "llm_cost_usd": 0.0002,
    }


def test_sql_writer_sends_the_rules_schema_and_question():
    llm = FakeLlmClient("<sql>SELECT 1</sql><assumption>None</assumption>")

    result = generate_sql_from_question(llm, "How many drives failed?", "SCHEMA TEXT")

    system_prompt, user_prompt, max_reply_tokens = llm.calls[0]
    assert system_prompt == SQL_WRITER_RULES
    assert max_reply_tokens == MAX_REPLY_TOKENS  # room for the model's thinking
    assert "SCHEMA TEXT" in user_prompt
    assert "How many drives failed?" in user_prompt
    assert result["sql_assumption"] is None  # "None" from the LLM means no assumption


def test_sql_writer_returns_the_reason_when_the_data_cannot_answer():
    llm = FakeLlmClient("<no_sql>The table holds no drive prices.</no_sql>")

    result = generate_sql_from_question(llm, "What does a 16 TB drive cost?", "SCHEMA TEXT")

    assert result["sql_query"] is None
    assert result["no_sql_reason"] == "The table holds no drive prices."


def test_sql_writer_handles_a_reply_in_the_wrong_format():
    llm = FakeLlmClient("Here is your query: SELECT 1")

    result = generate_sql_from_question(llm, "Anything", "SCHEMA TEXT")

    assert result["sql_query"] is None
    assert result["no_sql_reason"] == "The LLM reply contained no SQL query."
