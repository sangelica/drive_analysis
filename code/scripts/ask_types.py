"""Shared types for the question-answering feature (Phase 3).

Both adapters.py and ask_drivestats.py import these, so neither module has to
import the other.
"""
from dataclasses import dataclass
from enum import Enum


class AskStatus(str, Enum):
    """How a run ended. A str enum, so the value is saved as plain text, e.g. 'ok'."""
    OK = "ok"              # the query ran and the LLM answered
    NO_SQL = "no_sql"      # the data cannot answer the question, so no query was written
    REJECTED = "rejected"  # the G1 SQL Validator rejected the query
    STOPPED = "stopped"    # Athena stopped the query, e.g. at the G2 Scan Cap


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
    """Raised by AthenaQueryRunner.run_query when Athena marks the query FAILED."""
