"""Tests for code/scripts/zip_to_parquet.py.

Converts the first few days of a real quarter ZIP into a temporary folder,
then checks every Parquet file it wrote:
    1. the file is valid Parquet, not corrupt
    2. its failure count matches the source CSV inside the ZIP

Run from the project root:
    pytest code/test -v
"""
import os
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

# Make code/scripts importable (zip_to_parquet.py and config.py live there).
# Assumes this file is at code/test/ and scripts/ is a sibling of test/ (i.e., code/scripts/)
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

# config.py raises if DRIVE_BUCKET is missing; these tests never touch S3,
# so a placeholder lets them run on a machine without a .env file.
os.environ.setdefault("DRIVE_BUCKET", "test-bucket")

from config import ZIP_DIR  # noqa: E402
from zip_to_parquet import list_csv_files, zip_to_parquet  # noqa: E402

ZIP_PATH = ZIP_DIR / "data_Q1_2016.zip"
MAX_FILES = 1  # days to convert; keeps the test to a few seconds


@pytest.fixture(scope="module")
def parquet_files(tmp_path_factory):
    """Convert the first MAX_FILES days of ZIP_PATH; return the Parquet paths.

    Runs once for the whole module. Output goes to a temporary folder that
    pytest deletes afterwards, so data/parquet/ is never touched.
    """
    if not ZIP_PATH.exists():
        pytest.skip(f"test data not found: {ZIP_PATH}")

    out_dir = tmp_path_factory.mktemp("parquet")
    zip_to_parquet(ZIP_PATH, out_dir, max_files=MAX_FILES)

    files = sorted(out_dir.rglob("*.parquet"))
    assert len(files) == MAX_FILES, f"expected {MAX_FILES} Parquet files, got {len(files)}"
    return files


def csv_failures(day):
    """Return the failure count for one day, read straight from its CSV in the ZIP.

    Reads the raw CSV without zip_to_parquet's transform, so the comparison
    is independent of the code under test.

    Args:
        day: Date string, e.g. '2016-01-01'.
    """
    with zipfile.ZipFile(ZIP_PATH) as zf:
        # 'data_Q1_2016/2016-01-01.csv' -> '2016-01-01'
        matches = [n for n in list_csv_files(zf) if Path(n).stem == day]
        assert len(matches) == 1, f"no single CSV for {day} in the ZIP: {matches}"
        with zf.open(matches[0]) as f:
            df = pd.read_csv(f, usecols=["failure"])
    return int(df["failure"].sum())


def parquet_failures(path):
    """Return the failure count in one Parquet file, reading only that column."""
    table = pq.read_table(path, columns=["failure"])
    return pc.sum(table["failure"]).as_py() or 0  # sum of an empty column is None


def test_parquet_not_corrupt(parquet_files):
    """Every file has Parquet's magic bytes, readable metadata and readable data."""
    for path in parquet_files:
        data = path.read_bytes()
        # A Parquet file starts and ends with the 4 bytes 'PAR1'.
        assert data[:4] == b"PAR1", f"{path.name}: bad header"
        assert data[-4:] == b"PAR1", f"{path.name}: bad footer (truncated?)"

        pf = pq.ParquetFile(path)  # raises ArrowInvalid if the footer is corrupt
        assert pf.metadata.num_rows > 0, f"{path.name}: no rows"

        # Reading every column decodes every page, which catches corrupt data
        # that the metadata alone would not.
        table = pf.read()
        assert table.num_rows == pf.metadata.num_rows, f"{path.name}: row count mismatch"


def test_failure_count_matches_csv(parquet_files):
    """Each Parquet file has the same number of failures as its source CSV."""
    mismatches = []
    for path in parquet_files:
        day = path.stem  # '2016-01-01.parquet' -> '2016-01-01'
        expected = csv_failures(day)
        actual = parquet_failures(path)
        print(f"{day}: csv={expected} parquet={actual}")
        if actual != expected:
            mismatches.append(f"{day}: csv={expected}, parquet={actual}")

    # Report every mismatching day at once, not just the first.
    assert not mismatches, "failure counts differ:\n" + "\n".join(mismatches)
