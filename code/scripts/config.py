"""Project-wide paths and settings.

All paths are built from the project root, so scripts and notebooks work no
matter which directory they are run from. Values in the project's .env file
(or real environment variables, which take priority) override the defaults.
"""
import os
from pathlib import Path

# Project root: this file is code/scripts/config.py, so go up two folders
ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = ROOT / ".env"


def load_env(path):
    """Read KEY=VALUE lines from a .env file into os.environ (existing values win)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env(ENV_PATH)

# Local data folders
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
CSV_DIR = DATA_DIR / "csv"
PARQUET_DIR = DATA_DIR / "parquet"
ZIP_DIR = DATA_DIR / "zip"
MANIFEST_DIR = DATA_DIR / "manifest"

# S3 settings
BUCKET = os.environ.get("DRIVE_BUCKET")
if not BUCKET:
    raise ValueError(f"DRIVE_BUCKET is not set in {ENV_PATH} or the environment")

RAW_PREFIX = os.environ.get("RAW_PREFIX", "raw/drivestats/")
CURATED_PREFIX = os.environ.get("CURATED_PREFIX", "curated/drivestats/")
CURATED_TEMP_PREFIX = os.environ.get("CURATED_TEMP_PREFIX", "curated_temp/")
