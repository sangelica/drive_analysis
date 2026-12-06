import os
import sys
from pathlib import Path

import pytest

# Make code/scripts importable (check_and_ingest.py lives there).
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

# check_and_ingest reads these and creates its boto3 clients at import time,
# so they must be set before the import below; monkeypatch.setenv is too late.
os.environ.setdefault("DRIVE_BUCKET", "test-bucket")
os.environ.setdefault("GLUE_JOB", "test-job")
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-southeast-2")  # boto3.client() needs a region

import check_and_ingest  # noqa: E402
from check_and_ingest import handler, last_done, next_quarter  # noqa: E402


class DummyS3Client:
    # mock boto S3 client

    def __init__(self, keys=[]):
        self.uploaded = []
        self.keys = keys

    # params: resp, BUCKET, f"raw/drivestats/{name}"
    def upload_fileobj(self, Fileobj, Bucket, Key):
        self.uploaded.append((Fileobj, Bucket, Key))
        print(f"dummy upload_fileobj called for key {Key}")

    # last_done() reads resp.get("Contents", []), so return a dict like boto3's
    def list_objects_v2(self, Bucket=None, Prefix=None):
        print("dummy list_objects_v2 called.")
        keys = self.keys
        return {"Contents": [{"Key": k} for k in keys]}


class DummyGlueClient:
    """Stands in for boto3's Glue client; records job starts."""

    def __init__(self):
        self.runs = []

    # JobName=GLUE_JOB,
    # Arguments={"--bucket": BUCKET, "--quarter": quarter},
    def start_job_run(self, JobName, Arguments):
        self.runs.append((JobName, Arguments))
        return {"JobRunId": "jr_test"}


def test_url_connection_good(monkeypatch):
    """Quarter found case."""

    # Replace the module's clients; handler() looks them up in check_and_ingest.
    s3, glue = DummyS3Client(), DummyGlueClient()
    monkeypatch.setattr(check_and_ingest, "s3", s3)
    monkeypatch.setattr(check_and_ingest, "glue", glue)

    # A quarter that is not yet published (as of 2024-06-01).
    event = {"quarter": "2024Q2"}
    result = handler(event, None)
    assert result == {"quarter": "2024Q2", "status": "ingested", "glue_run": "jr_test"}

def test_url_connection_bad(monkeypatch):
    """Quarter not found case."""

    # Replace the module's clients; handler() looks them up in check_and_ingest.
    s3, glue = DummyS3Client(), DummyGlueClient()
    monkeypatch.setattr(check_and_ingest, "s3", s3)
    monkeypatch.setattr(check_and_ingest, "glue", glue)

    # A quarter that is not yet published (as of 2024-06-01).
    event = {"quarter": "2029Q2"}
    result = handler(event, None)
    assert result == {"quarter": "2029Q2", "status": "not published yet"}

def test_last_done(monkeypatch):
    """Test case for valid quarter. Test latest is returned."""
    monkeypatch.setenv("START_AFTER", "2016Q4")  # read at call time, so setenv works here

    s3 = DummyS3Client(keys=["_manifests/drivestats/2018Q1.json", "_manifests/drivestats/2017Q1.json"])
    glue = DummyGlueClient()

    monkeypatch.setattr(check_and_ingest, "s3", s3)
    monkeypatch.setattr(check_and_ingest, "glue", glue)

    last_done_quarter = last_done()
    assert last_done_quarter == "2018Q1"

def test_last_done_empty(monkeypatch):
    """Test case for no done markers."""
    monkeypatch.setenv("START_AFTER", "2016Q4")  # read at call time, so setenv works here

    s3 = DummyS3Client()
    glue = DummyGlueClient()

    monkeypatch.setattr(check_and_ingest, "s3", s3)
    monkeypatch.setattr(check_and_ingest, "glue", glue)

    last_done_quarter = last_done()
    assert last_done_quarter == "2016Q4"

def test_next_quarter():
    """Test case for_get_next_quarter"""

    next_quarter_value = next_quarter(q="2025Q2")
    assert next_quarter_value == "2025Q3"

    next_quarter_value = next_quarter(q="2029Q4")
    assert next_quarter_value == "2030Q1"
    