"""Shared types for the question-answering feature (Phase 3).

Both adapters.py and ask_drivestats.py import these, so neither module has to
import the other.
"""
from dataclasses import dataclass
from enum import Enum

# The only database and table a question may read. The G1 SQL Validator checks the
# table name, and the Query Runner runs every query in this database.
ALLOWED_DATABASE = "db_smart_logs"
ALLOWED_TABLE_NAME = f"{ALLOWED_DATABASE}.drivestats"


class AskStatus(str, Enum):
    """How a run ended. A str enum, so the value is saved as plain text, e.g. 'ok'."""
    OK = "ok"              # the query ran and the LLM answered
    NO_SQL = "no_sql"      # the data cannot answer the question, so no query was written
    REJECTED = "rejected"  # the G1 SQL Validator rejected the query
    STOPPED = "stopped"    # Athena stopped the query at the G2 Scan Cap
    FAILED = "failed"      # Athena failed the query for another reason, e.g. a misspelt column


class LlmProvider(str, Enum):
    """Who runs the LLM. The values match the LLM_PROVIDER setting."""
    BEDROCK = "bedrock"      # Amazon Bedrock
    ANTHROPIC = "anthropic"  # the Claude API


@dataclass
class AthenaQueryResult:
    """What AthenaQueryRunner.run_query returns for one query."""
    result_rows: list    # each row a dict of column name -> value
    bytes_scanned: int
    cost_usd: float


class AthenaQueryStoppedError(Exception):
    """Raised by AthenaQueryRunner.run_query when the G2 Scan Cap stopped the query."""
