"""
This is a Glue Python shell script that converts one quarter of Backblaze
Drive Stats from a ZIP of daily CSV files into one Parquet file per day.

    In:  s3://<bucket>/raw/drivestats/data_Q1_2016.zip  (one CSV per day)
    Out: s3://<bucket>/curated/drivestats/year=2016/month=01/2016-01-01.parquet, ...
         s3://<bucket>/_manifests/drivestats/2016Q1.json (done-marker: rows per day)

Job parameters:
    --bucket     S3 bucket name (passed per run, never hard-coded)
    --quarter    Quarter to convert, e.g. 2016Q1
    --max_files  Optional: convert only the first N days (test runs)

zip_to_parquet.py must be uploaded to S3 and listed in the job's
--extra-py-files, so Glue can import it.
"""
import json
import sys

import boto3    # AWS SDK: calls AWS services such as S3
import pandas
import pyarrow  # Parquet engine for pandas; fails here, before any work, if Glue lacks it
import s3fs  # opens S3 objects like local files
from awsglue.utils import getResolvedOptions  # reads job parameters; exists only in Glue

from zip_to_parquet import zip_to_parquet  # our module, from --extra-py-files

# Library check: Glue's versions differ from your Mac's.
print(f"pandas {pandas.__version__}, pyarrow {pyarrow.__version__}")

# Read the job parameters (names without "--"; values are strings).
args = getResolvedOptions(sys.argv, ["bucket", "quarter"])
bucket, quarter = args["bucket"], args["quarter"]

# getResolvedOptions fails on a missing name, so read the optional one separately.
max_files = None
if "--max_files" in sys.argv:
    max_files = int(getResolvedOptions(sys.argv, ["max_files"])["max_files"])

# '2016Q1' -> 'raw/drivestats/data_Q1_2016.zip'
zip_key = f"raw/drivestats/data_{quarter[4:]}_{quarter[:4]}.zip"

# Convert the ZIP straight from S3, without downloading it first.
# Path is "bucket/key", no "s3://": e.g. 'my-bucket/raw/drivestats/data_Q1_2016.zip'
print(f"Converting {bucket}/{zip_key} to Parquet, max_files={max_files}")
with s3fs.S3FileSystem().open(f"{bucket}/{zip_key}", "rb") as f:
    manifest = zip_to_parquet(
        f,
        parquet_file_path=None,  # no local copy in Glue
        max_files=max_files,
        s3_prefix="curated/drivestats/",
        bucket=bucket,
    )

print(f"{quarter}: {len(manifest)} days, {sum(manifest.values()):,} rows")

# Write the done-marker that tells the Lambda this quarter is finished.
# Only for a full run, so a test run never marks the quarter done.
if max_files is None:
    boto3.client("s3").put_object(
        Bucket=bucket,
        Key=f"_manifests/drivestats/{quarter}.json",
        Body=json.dumps(manifest, indent=1),
    )
    print(f"done-marker written: _manifests/drivestats/{quarter}.json")
