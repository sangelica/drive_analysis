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
MANIFEST_PREFIX = os.environ.get("MANIFEST_PREFIX", "_manifests/drivestats/")
REPORT_PREFIX = os.environ.get("REPORT_PREFIX", "reports/drivestats/")

# Report settings (drive_report.py, run_report.py, the Streamlit app)
SQL_DIR = ROOT / "code" / "athena_sql"
SMART_CSV = ROOT / "docs" / "smart_attributes.csv"
ATHENA_WORKGROUP = os.environ.get("ATHENA_WORKGROUP", "primary")
# Where Athena writes query results, e.g. 's3://<bucket>/athena-results/'.
# None uses the location already set on the workgroup.
ATHENA_OUTPUT = os.environ.get("ATHENA_OUTPUT")
# Who runs the model that writes the text: 'bedrock' or 'anthropic' (the Claude API).
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "bedrock")
# Model ID for that provider, e.g. 'au.anthropic.claude-haiku-5-5' (Bedrock) or
# 'claude-haiku-5-5' (Claude API). Checked when a report is made, not here,
# so scripts that don't write reports still run without it.
MODEL_ID_SETTING = "ANTHROPIC_MODEL_ID" if LLM_PROVIDER == "anthropic" else "BEDROCK_MODEL_ID"
MODEL_ID = os.environ.get(MODEL_ID_SETTING)
# Region for Bedrock if the model isn't offered in your default AWS region; None uses the default.
BEDROCK_REGION = os.environ.get("BEDROCK_REGION")
# LLM prices in US dollars per million tokens, for the cost shown with each report and answer.
# They depend on the model and the provider, so update them when MODEL_ID changes.
# Not set: the tokens are still shown, but the LLM cost is left out.
LLM_INPUT_PRICE_PER_MTOK = (float(os.environ["LLM_INPUT_PRICE_PER_MTOK"])
                            if os.environ.get("LLM_INPUT_PRICE_PER_MTOK") else None)
LLM_OUTPUT_PRICE_PER_MTOK = (float(os.environ["LLM_OUTPUT_PRICE_PER_MTOK"])
                             if os.environ.get("LLM_OUTPUT_PRICE_PER_MTOK") else None)

# Question page settings (Phase 3: read by ask_factory.py)
# AWS profile in ~/.aws/config that acts as the app's role, e.g. 'drivestats-query'.
# The question page refuses to run without it, so LLM-written SQL always runs under the role's policy.
ASK_AWS_PROFILE = os.environ.get("ASK_AWS_PROFILE")
# Athena workgroup with the 1 GB scan cap, e.g. 'drivestats_query_workgroup'.
ASK_WORKGROUP = os.environ.get("ASK_WORKGROUP")
# Athena price in US dollars per terabyte scanned, for the cost shown with each answer.
ATHENA_PRICE_PER_TB = float(os.environ["ATHENA_PRICE_PER_TB"]) if os.environ.get("ATHENA_PRICE_PER_TB") else None
# LIMIT added to each query and the most rows sent to the LLM.
ASK_MAX_ROWS = int(os.environ.get("ASK_MAX_ROWS", "50"))
# S3 folder for the Query History records; the app's role may write only here.
ASK_PREFIX = os.environ.get("ASK_PREFIX", "asks/drivestats/")

# The Claude API key is not read here: the anthropic library reads ANTHROPIC_API_KEY
# from the environment, which load_env() fills from .env.
