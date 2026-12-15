"""Tests for run_athena in drive_report.py, using a dummy Athena client instead of AWS."""
import pytest

from drive_report import run_athena


class DummyAthena:
    """Stands in for a boto3 Athena client: records the start call and returns canned results."""

    def __init__(self, state="SUCCEEDED", reason="", bytes_scanned=1234):
        self.state = state
        self.reason = reason
        self.bytes_scanned = bytes_scanned
        self.start_calls = []

    def start_query_execution(self, **kwargs):
        self.start_calls.append(kwargs)
        return {"QueryExecutionId": "query-1"}

    def get_query_execution(self, QueryExecutionId):
        return {"QueryExecution": {
            "Status": {"State": self.state, "StateChangeReason": self.reason},
            "Statistics": {"DataScannedInBytes": self.bytes_scanned},
        }}

    def get_paginator(self, name):
        return self

    def paginate(self, QueryExecutionId):
        # One page: the header row, then one data row.
        return [{"ResultSet": {"Rows": [
            {"Data": [{"VarCharValue": "month"}, {"VarCharValue": "failures"}]},
            {"Data": [{"VarCharValue": "1"}, {"VarCharValue": "310"}]},
        ]}}]


def test_returns_only_the_rows_by_default():
    rows = run_athena(DummyAthena(), "SELECT 1", "test_workgroup")
    assert rows == [{"month": 1, "failures": 310}]


def test_returns_the_rows_and_bytes_scanned_with_bytes():
    rows, bytes_scanned = run_athena(DummyAthena(bytes_scanned=5678), "SELECT 1", "test_workgroup",
                                     with_bytes=True)
    assert rows == [{"month": 1, "failures": 310}]
    assert bytes_scanned == 5678


def test_sends_the_database_when_given():
    athena = DummyAthena()
    run_athena(athena, "SELECT 1", "test_workgroup", database="db_smart_logs")
    assert athena.start_calls[0]["QueryExecutionContext"] == {
        "Catalog": "AwsDataCatalog", "Database": "db_smart_logs"}


def test_sends_no_database_by_default():
    athena = DummyAthena()
    run_athena(athena, "SELECT 1", "test_workgroup")
    assert "QueryExecutionContext" not in athena.start_calls[0]


def test_raises_with_the_state_and_reason_when_cancelled():
    athena = DummyAthena(state="CANCELLED", reason="Bytes scanned limit was exceeded")
    with pytest.raises(RuntimeError) as error:
        run_athena(athena, "SELECT 1", "test_workgroup")
    assert str(error.value) == "Athena query CANCELLED: Bytes scanned limit was exceeded"
