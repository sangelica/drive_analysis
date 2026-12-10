# CLAUDE.md

Serverless data lake on AWS for Backblaze Drive Stats (daily SMART snapshots, one row per drive per day): S3 → Parquet → Athena. See [README.md](README.md) for Phase 1 results and setup.

## Current work: Phase 2

The plan is [docs/phase2_plan.md](docs/phase2_plan.md), a copy of the Claude Doc at https://claude.ai/artifact/965206f0-22f0-468e-8a5b-a8cc16841abb. The Doc is the source of truth: re-read it (Claude Docs connector) if the copy may be stale.

Pipeline: EventBridge Scheduler (weekly) → Lambda `check_and_ingest` streams the quarter ZIP to `raw/drivestats/` → Glue Python shell job `convert_quarter.py` writes `curated/drivestats/year=YYYY/month=MM/YYYY-MM-DD.parquet` plus a done-marker in `_manifests/drivestats/` → Athena table `drivestats` with partition projection. Build steps 2.1–2.6.

## Working rules 

- Each plan step ends with a review. Don't push to Git or create AWS resources for the next step without the user's go-ahead.
- Never hard-code the bucket name, account ID or region in code or SQL. Locally it comes from `.env` (`DRIVE_BUCKET`, see [.env.example](.env.example)); Lambda uses environment variables, Glue uses job parameters.
- Cast column types explicitly; never let pandas infer them per file (causes Athena `HIVE_BAD_DATA`). `smart_*` → float64, `failure` → int32, `capacity_bytes` → int64, other non-core columns → string.

## Code conventions

- Local paths and settings come from [code/scripts/config.py](code/scripts/config.py) (`ROOT`, `CSV_DIR`, `PARQUET_DIR`, `ZIP_DIR`, `BUCKET`, `RAW_PREFIX`, `CURATED_PREFIX`, `CURATED_TEMP_PREFIX`). Don't use `../../` style relative paths.
- Notebooks in `code/scripts/` make `config` importable by walking up from the working directory to `code/` and adding it to `sys.path`.
- Athena SQL lives in `code/athena_sql/`, numbered in run order (`NN_description.sql`); `${DRIVE_BUCKET}` is a placeholder filled at run time.
- Python environment: `.venv/` (Python 3.12), packages pinned in `requirements.txt`. Glue runs Python 3.9 / pandas 1.4.2, so code meant for Glue must work on both.
- I want coding style and structyre to follow code/scripts/zip_to_parquet.py. I don't want fancy coding syntax unless there is a real benefit for performance.
- Comments are concise and high level: one line saying what the step does and why, not how the library works internally. Add a detail only if it's non-obvious.
  - Unfamiliar libraries get a short note on the import line, e.g. `import s3fs  # opens S3 objects like local files`.
  - Where a value has a non-obvious form, show one example, e.g. `# '2016Q1' -> 'raw/drivestats/data_Q1_2016.zip'`.
  - A script's docstring says what it does in general.
  - A comment about setup or a tool option says what the reader must do and why, not just the option's name, e.g. "zip_to_parquet.py must be uploaded to S3 and listed in the job's --extra-py-files, so Glue can import it", not "attached with --extra-py-files".

## Documentation conventions
- For readmes and documentation, use complete sentences whenever possible. Do not use semicolons to separate phrases in sentences.

## Layout

- `code/scripts/config.py`: local paths and settings
- `code/scripts/`: notebooks (`to_parquet.ipynb`, `zip_to_parquet.ipynb`)
- `code/scripts/drive_report.py`: Bedrock report logic (Athena facts, then Bedrock text). No UI code and no `config` import, so it can move to a Lambda
- `code/app/`: Streamlit app (UI only, calls `drive_report.py`)
- `code/athena_sql/`: Athena DDL and queries
- `data/csv/`, `data/parquet/`, `data/zip/`: local data copies
- `docs/`: plans
