"""Checks that the AWS setup from build step 3 (G2 Scan Cap, G3 Access Policy) still works.

These tests call real AWS, unlike every other test in code/tests/, so they are
skipped unless RUN_AWS_TESTS=1 is set. One run costs about $0.0002: three
Athena queries billed at the 10 MB minimum. Run them after changing the
workgroup, the role or its policy:

    RUN_AWS_TESTS=1 .venv/bin/pytest code/tests/test_aws_setup.py -v

The tests use two AWS profiles from ~/.aws/config:
- ASK_AWS_PROFILE (default 'drivestats-query'): the app's restricted role.
- the default profile: your own IAM user, needed only to create and delete
  the temporary cap-test workgroup, which the role is not allowed to do.
The bucket name and region are never written here. The bucket is read from
the workgroup's result location, and the region from the AWS profile.
"""
import os

import boto3  # AWS SDK for Python
import pytest
from botocore.exceptions import ClientError  # raised when AWS refuses a call

from drive_report import run_athena

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_AWS_TESTS") != "1",
    reason="calls real AWS; set RUN_AWS_TESTS=1 to run",
)

ASK_AWS_PROFILE = os.environ.get("ASK_AWS_PROFILE", "drivestats-query")
ASK_WORKGROUP = os.environ.get("ASK_WORKGROUP", "drivestats_query_workgroup")
ROLE_NAME = "drivestats_query_role"
RESULTS_FOLDER = "athena_results/drivestats_query/"
SCAN_CAP_BYTES = 1073741824  # 1 GB
CAPTEST_WORKGROUP = "drivestats_captest"
CAPTEST_CAP_BYTES = 10485760  # 10 MB, the smallest cap Athena allows
QUERY_TIMEOUT_SECONDS = 60

# Reads one day, so it scans almost nothing.
SMALL_QUERY = (
    'SELECT COUNT(*) AS drive_days FROM db_smart_logs.drivestats '
    "WHERE year = 2025 AND month = 1 AND \"date\" = DATE '2025-01-01'"
)
# Reads one column for a month: more than 10 MB but far less than 1 GB.
CAPTEST_QUERY = "SELECT AVG(smart_9_raw) FROM db_smart_logs.drivestats WHERE year = 2025 AND month = 1"


@pytest.fixture(scope="module")
def role_session():
    """boto3 session that acts as the app's role."""
    return boto3.Session(profile_name=ASK_AWS_PROFILE)


@pytest.fixture(scope="module")
def admin_session():
    """boto3 session for your own IAM user (the default profile)."""
    return boto3.Session()


@pytest.fixture(scope="module")
def workgroup_config(role_session):
    """Configuration of the app's workgroup, read with the role's permissions."""
    athena = role_session.client("athena")
    return athena.get_work_group(WorkGroup=ASK_WORKGROUP)["WorkGroup"]["Configuration"]


@pytest.fixture(scope="module")
def bucket(workgroup_config):
    """Bucket name, taken from the workgroup's result location."""
    # 's3://<bucket>/athena_results/drivestats_query/' -> '<bucket>'
    output_location = workgroup_config["ResultConfiguration"]["OutputLocation"]
    return output_location.split("/")[2]


def test_role_profile_acts_as_the_app_role(role_session):
    arn = role_session.client("sts").get_caller_identity()["Arn"]
    assert f":assumed-role/{ROLE_NAME}/" in arn


def test_workgroup_enforces_the_scan_cap(workgroup_config):
    assert workgroup_config["BytesScannedCutoffPerQuery"] == SCAN_CAP_BYTES
    # Without this, a client could send its own settings and skip the cap.
    assert workgroup_config["EnforceWorkGroupConfiguration"] is True


def test_workgroup_writes_results_to_its_own_folder(workgroup_config):
    output_location = workgroup_config["ResultConfiguration"]["OutputLocation"]
    assert output_location.endswith(RESULTS_FOLDER)


def test_role_can_query_drivestats_in_its_workgroup(role_session):
    rows = run_athena(role_session.client("athena"), SMALL_QUERY, ASK_WORKGROUP,
                      timeout_seconds=QUERY_TIMEOUT_SECONDS)
    assert int(rows[0]["drive_days"]) > 0


def test_role_cannot_use_another_workgroup(role_session):
    athena = role_session.client("athena")
    with pytest.raises(ClientError) as error:
        athena.start_query_execution(QueryString="SELECT 1", WorkGroup="primary")
    assert error.value.response["Error"]["Code"] == "AccessDeniedException"


def test_role_cannot_read_another_table(role_session):
    # smart_log is a real table in the same database, so a failure here means access was denied.
    sql = "SELECT COUNT(*) FROM db_smart_logs.smart_log"
    with pytest.raises(RuntimeError) as error:
        run_athena(role_session.client("athena"), sql, ASK_WORKGROUP,
                   timeout_seconds=QUERY_TIMEOUT_SECONDS)
    assert "FAILED" in str(error.value)


def test_role_cannot_create_a_table(role_session, admin_session, bucket):
    table_name = "setup_test_denied"
    sql = (
        f"CREATE EXTERNAL TABLE db_smart_logs.{table_name} (x int) "
        f"LOCATION 's3://{bucket}/curated_temp/{table_name}/'"
    )
    try:
        with pytest.raises(RuntimeError) as error:
            run_athena(role_session.client("athena"), sql, ASK_WORKGROUP,
                       timeout_seconds=QUERY_TIMEOUT_SECONDS)
        assert "FAILED" in str(error.value)
    finally:
        # If the role was wrongly allowed to create the table, remove it again.
        try:
            admin_session.client("glue").delete_table(DatabaseName="db_smart_logs", Name=table_name)
        except ClientError:
            pass


def test_role_cannot_write_outside_its_folders(role_session, bucket):
    s3 = role_session.client("s3")
    with pytest.raises(ClientError) as error:
        s3.put_object(Bucket=bucket, Key="curated/drivestats/setup_test_denied.txt", Body=b"x")
    assert error.value.response["Error"]["Code"] == "AccessDenied"


def test_scan_cap_cancels_a_large_query(admin_session, workgroup_config):
    # A temporary workgroup with a 10 MB cap shows how Athena stops a query,
    # without paying for the 1 GB a test against the real cap would need.
    athena = admin_session.client("athena")
    output_location = workgroup_config["ResultConfiguration"]["OutputLocation"]
    captest_location = output_location.replace(RESULTS_FOLDER, "athena_results/drivestats_captest/")
    athena.create_work_group(
        Name=CAPTEST_WORKGROUP,
        Configuration={
            "ResultConfiguration": {"OutputLocation": captest_location},
            "EnforceWorkGroupConfiguration": True,
            "BytesScannedCutoffPerQuery": CAPTEST_CAP_BYTES,
        },
    )
    try:
        with pytest.raises(RuntimeError) as error:
            run_athena(athena, CAPTEST_QUERY, CAPTEST_WORKGROUP, timeout_seconds=QUERY_TIMEOUT_SECONDS)
        # AthenaQueryRunner relies on this exact state and reason to report the status 'stopped'.
        assert "CANCELLED" in str(error.value)
        assert "Bytes scanned limit was exceeded" in str(error.value)
    finally:
        athena.delete_work_group(WorkGroup=CAPTEST_WORKGROUP, RecursiveDeleteOption=True)
