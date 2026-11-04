import io
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import boto3

from config import CSV_DIR, PARQUET_DIR, ZIP_DIR, BUCKET, RAW_PREFIX, CURATED_PREFIX


def list_csv_files(zf):
    """Return the daily CSV names inside an open ZIP, in date order.

    Skips the "__MACOSX" copies that ZIPs made on a Mac sometimes contain.

    Args:
        zf: An open zipfile.ZipFile.

    Returns:
        A sorted list of member names, e.g. ['data_Q1_2016/2016-01-01.csv', ...].
    """
    return sorted(
        name for name in zf.namelist()
        if name.endswith(".csv") and "__MACOSX" not in name
    )


def read_csv_from_zip(zf, name):
    """Read one CSV inside the ZIP into a DataFrame, without extracting it.

    Args:
        zf: An open zipfile.ZipFile.
        name: Member name, e.g. 'data_Q1_2016/2016-01-01.csv'.

    Returns:
        The CSV's rows as a DataFrame.
    """
    # low_memory=False reads the whole file before choosing column types,
    # so a column doesn't get mixed types across internal chunks.
    with zf.open(name) as f:
        return pd.read_csv(f, low_memory=False)


# Fixed types for the non-SMART columns, so every day gets the same schema.
# Explicit types stop pandas from guessing per file, which caused Phase 1's
# HIVE_BAD_DATA error. The Athena type each one becomes is in the comment.
# 'date' is handled separately in fix_dtypes(), since it needs parsing.
CORE_TYPES = {
    "serial_number": "string",   # STRING
    "model": "string",           # STRING
    "capacity_bytes": "int64",   # BIGINT
    "failure": "int32",          # INT; 1 = the drive's last working day, else 0
}


def clean_column_names(df):
    """Return df with column names lowercased and non-alphanumerics replaced by '_'.

    Backblaze's names are already clean, so this is a safety net for future
    files. Example: 'SMART 5 Raw' -> 'smart_5_raw'.

    Args:
        df: One day's DataFrame.

    Returns:
        A new DataFrame with cleaned column names; df itself is unchanged.
    """
    cleaned = (
        df.columns.str.strip()
        .str.lower()
        .str.replace(r"[^0-9a-z]+", "_", regex=True)  # runs of other characters -> '_'
        .str.strip("_")                               # no leading/trailing '_'
    )
    return df.set_axis(cleaned, axis="columns")


def fix_dtypes(df):
    """Return a copy of df with every column cast to its fixed, Athena-friendly type.

    Rules:
        date          -> datetime.date (Parquet/Athena DATE)
        CORE_TYPES    -> the listed type; raises if a value can't be cast
        smart_*       -> float64 (DOUBLE); bad or blank values become NaN -> NULL
        anything else -> string (datacenter, vault_id, ...)

    Args:
        df: One day's DataFrame, with cleaned column names.

    Returns:
        A new DataFrame with converted columns; df itself is unchanged.

    Raises:
        ValueError: a date or CORE_TYPES column holds a value that can't be cast.
    """
    df = df.copy()  # don't modify the caller's DataFrame
    for col in df.columns:
        if col == "date":
            # Parse the text, keep only the date part (datetime.date),
            # which PyArrow writes as DATE.
            df[col] = pd.to_datetime(df[col]).dt.date
        elif col in CORE_TYPES:
            # Fail loudly: a bad core value should stop the run, not
            # silently become NULL.
            df[col] = df[col].astype(CORE_TYPES[col])
        elif col.startswith("smart_"):
            # float64 because int64 can't hold NaN (missing SMART values).
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
        else:
            df[col] = df[col].astype("string")
    return df


def transform(df):
    """Step 3: clean column names, then fix data types.

    Names are cleaned first because fix_dtypes() matches on them.

    Args:
        df: One day's DataFrame, as read from its CSV.

    Returns:
        A new, transformed DataFrame.
    """
    return fix_dtypes(clean_column_names(df))


def partition_prefix(day):
    """Return the Hive-style relative path for one day's Parquet file.

    The path depends only on the day, so a re-run overwrites the same file
    instead of adding a duplicate.

    Args:
        day: Date string, e.g. '2016-01-01'.

    Returns:
        e.g. 'year=2016/month=01/2016-01-01.parquet'.
    """
    return f"year={day[:4]}/month={day[5:7]}/{day}.parquet"


def to_parquet_bytes(df):
    """Step 4: serialise df to Parquet in memory.

    Args:
        df: The transformed DataFrame.

    Returns:
        The Parquet file's bytes (Snappy-compressed, no index column).
    """
    buf = io.BytesIO()
    df.to_parquet(buf, engine="pyarrow", index=False)
    return buf.getvalue()


def save_local(out_dir, prefix, parquet_data):
    """Write Parquet bytes to out_dir/prefix, creating the partition folders.

    Args:
        out_dir: Root output folder, e.g. PARQUET_DIR / 'drivestats'.
        prefix: Relative path from partition_prefix(),
            e.g. 'year=2016/month=01/2016-01-01.parquet'.
        parquet_data: The Parquet file's bytes from to_parquet_bytes().

    Returns:
        The full Path of the written file.
    """
    path = Path(out_dir) / prefix
    path.parent.mkdir(parents=True, exist_ok=True)  # e.g. .../year=2016/month=01/
    path.write_bytes(parquet_data)
    return path


def upload_to_s3(s3, bucket, s3_prefix, prefix, parquet_data):
    """Step 5: upload Parquet bytes to s3://bucket/s3_prefix + prefix.

    The S3 key depends only on the day, so a re-run overwrites the same
    object instead of adding a duplicate.

    Args:
        s3: A boto3 S3 client; credentials come from your AWS profile or role.
        bucket: Bucket name, e.g. BUCKET from config.
        s3_prefix: Root "folder" in the bucket, ending in '/',
            e.g. 'curated/drivestats/'.
        prefix: Relative path from partition_prefix(),
            e.g. 'year=2016/month=01/2016-01-01.parquet'.
        parquet_data: The Parquet file's bytes from to_parquet_bytes().

    Returns:
        The S3 URI of the uploaded object.
    """
    key = f"{s3_prefix}{prefix}"  # S3 has no real folders: the key is the full path
    # put_object sends the bytes in one request; fine for one day's file
    # (a few MB). It raises botocore's ClientError on failure (no access,
    # bucket missing), which stops the run.
    s3.put_object(Bucket=bucket, Key=key, Body=parquet_data)
    return f"s3://{bucket}/{key}"


def zip_to_parquet(zip_file_path, parquet_file_path=None, max_files=None,
                   s3_prefix=None, bucket=BUCKET):
    """Convert a zipped CSV file to Parquet format.

    The ZIP holds one CSV per day; each day is processed on its own, so only
    one day's DataFrame is in memory at a time.

    Args:
        zip_file_path: Path to the quarter's ZIP, e.g. data/zip/data_Q1_2016.zip.
        parquet_file_path: Folder for the Parquet output; None skips saving locally.
        max_files: Process only the first N CSVs, for testing; None means all.
        s3_prefix: Root "folder" in the bucket to upload to, e.g.
            'curated/drivestats/'; None (the default) skips the upload.
        bucket: S3 bucket name; defaults to DRIVE_BUCKET from .env.
    """
    # One client for the whole run, created only if we upload.
    s3 = boto3.client("s3") if s3_prefix is not None else None

    with zipfile.ZipFile(zip_file_path) as zf:
        # Step 1
        # There will be a loop on csv files in the zip file
        names = list_csv_files(zf)
        print(f"{len(names)} CSV files in {Path(zip_file_path).name}")

        for name in names[:max_files]:  # names[:None] keeps every name
            day = Path(name).stem  # 'data_Q1_2016/2016-01-01.csv' -> '2016-01-01'

            # Step 2
            # Read one csv file from the zip file into a DataFrame
            # input: csv file, output: DF
            df = read_csv_from_zip(zf, name)
            print(f"{day}: {len(df)} rows, {len(df.columns)} columns {df['failure'].sum()}")

            # Transform the dataframe
            # Step 3
            # 1. Fix the column names to be lowercase and replace spaces with underscores
            # 2. Fix data types to be compatible with Athena
            # input: DF, output: transformed DF
            df = transform(df)

            # Step 4
            # Save the DataFrame to Parquet format.
            # Always make the Parquet bytes in memory (Step 5 uploads them);
            # if parquet_file_path is set, also save them as a file on disk.
            # input: transformed DF, output: parquet bytes
            prefix = partition_prefix(day)
            parquet_data = to_parquet_bytes(df)
            if parquet_file_path is not None:
                path = save_local(parquet_file_path, prefix, parquet_data)
                print(f"{day}: saved {path} ({len(parquet_data) / 1e6:.1f} MB)")

                # import pyarrow.parquet as pq

                # pf = pq.ParquetFile(path)          # raises ArrowInvalid if the file is broken or isn't Parquet
                # print(pf.metadata)                 # rows, row groups, columns, created_by
                # pf.read()                          # reads every page; fails on corrupt data
                # print(f"{day}: Parquet file is valid")


            # Step 5
            # Upload the Parquet file to S3 bucket.
            #input: parquet buffer, output: parquet file in S3 bucket
            if s3 is not None:
                uri = upload_to_s3(s3, bucket, s3_prefix, prefix, parquet_data)
                print(f"{day}: uploaded {uri}")

def main():
    # test values in config file by printing them
    print(f"CSV_DIR: {CSV_DIR}")
    print(f"PARQUET_DIR: {PARQUET_DIR}")
    print(f"BUCKET: {BUCKET}")
    print(f"RAW_PREFIX: {RAW_PREFIX}")
    print(f"CURATED_PREFIX: {CURATED_PREFIX}")

    zip_to_parquet(ZIP_DIR / "data_Q1_2016.zip", PARQUET_DIR, max_files=2, s3_prefix=CURATED_PREFIX, bucket=BUCKET)


if __name__ == "__main__":
    main()
