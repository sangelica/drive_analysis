"""Lambda check_and_ingest: fetch the next Backblaze quarter, then start Glue.

Event:
    {}                      -> work out the next quarter from the done-markers
    {"quarter": "2017Q1"}   -> fetch that quarter (manual trigger)

Environment variables:
    DRIVE_BUCKET  S3 bucket name
    GLUE_JOB      Glue job to start after the download
    START_AFTER   Quarter before the first one to ingest; used only when no
                  done-markers exist yet (e.g. 2016Q4)
"""
import os
import urllib.error
import urllib.request

import boto3

BASE = "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data"
BUCKET = os.environ["DRIVE_BUCKET"]
GLUE_JOB = os.environ["GLUE_JOB"]

# Clients are created once per container and reused by warm invocations.
s3 = boto3.client("s3")
glue = boto3.client("glue")


def next_quarter(q: str) -> str:
    """Return the quarter after ``q``: '2026Q2' -> '2026Q3', '2026Q4' -> '2027Q1'."""
    year, n = int(q[:4]), int(q[5])
    # n // 4 is 1 only for Q4, which rolls the year; n % 4 + 1 wraps 4 -> 1.
    return f"{year + n // 4}Q{n % 4 + 1}"


def last_done() -> str:
    """Return the newest finished quarter, or START_AFTER if there is none.

    Done-markers are named '<quarter>.json', e.g. '2017Q1.json'. 'YYYYQn'
    strings sort in time order, so max() returns the newest.
    """
    resp = s3.list_objects_v2(Bucket=BUCKET, Prefix="_manifests/drivestats/")
    # '_manifests/drivestats/2017Q1.json' -> '2017Q1'
    done = [
        obj["Key"].rsplit("/", 1)[-1][:-5]
        for obj in resp.get("Contents", [])
    ]
    return max(done) if done else os.environ["START_AFTER"]


def handler(event: dict, context) -> dict:
    """Lambda entry point: download one quarter's ZIP and start the Glue job.

    Args:
        event: Run input; an optional "quarter" key forces that quarter.
        context: Lambda runtime information (unused).

    Returns:
        {"quarter": ..., "status": "not published yet"} on HTTP 404, or
        {"quarter": ..., "status": "ingested", "glue_run": <JobRunId>}.

    Raises:
        urllib.error.HTTPError: any HTTP error other than 404.
    """
    quarter = event.get("quarter") or next_quarter(last_done())
    name = f"data_{quarter[4:]}_{quarter[:4]}.zip"  # '2017Q1' -> 'data_Q1_2017.zip'

    try:
        resp = urllib.request.urlopen(f"{BASE}/{name}", timeout=60)
    except urllib.error.HTTPError as e:
        if e.code == 404:  # not published yet: a normal result, not an error
            return {"quarter": quarter, "status": "not published yet"}
        raise  # any other HTTP error is real: fail the run so it shows in logs

    # Stream the HTTP body straight to S3 as a multipart upload (8 MB parts),
    # so the ZIP never sits whole in memory or in /tmp.
    s3.upload_fileobj(resp, BUCKET, f"raw/drivestats/{name}")

    # Hand the heavy conversion to Glue; the Lambda returns without waiting.
    run = glue.start_job_run(
        JobName=GLUE_JOB,
        Arguments={"--bucket": BUCKET, "--quarter": quarter},
    )
    return {"quarter": quarter, "status": "ingested", "glue_run": run["JobRunId"]}