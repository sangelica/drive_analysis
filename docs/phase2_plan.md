# Drive Reliability Data Lake — Phase 2 Proposal

> Copied from the Claude Doc https://claude.ai/artifact/965206f0-22f0-468e-8a5b-a8cc16841abb on 2026-12-15 (doc revision 52). The doc is the source of truth; its two architecture diagrams are only in the doc, and the checklist links point to this file's headings.

Nov 3, 2026 · @Angel

**Contents**

- [Progress](#progress)
- [Checklist by phase](#checklist-by-phase)
- [Goal and scope](#goal-and-scope)
- [Key design decisions](#key-design-decisions)
- [Architecture](#architecture)
- [Step-by-step build](#step-by-step-build)
  - [2.1 Convert script, run locally](#21-convert-script-run-locally)
  - [2.2 Same script as a Glue Python shell job](#22-same-script-as-a-glue-python-shell-job)
  - [2.3 Partitioned Athena table](#23-partitioned-athena-table)
  - [2.4 Lambda: check for a new quarter and download it](#24-lambda-check-for-a-new-quarter-and-download-it)
  - [2.5 Weekly schedule](#25-weekly-schedule)
  - [2.6 End-to-end gate test](#26-end-to-end-gate-test)
- [Security in Phase 2](#security-in-phase-2)
- [Cost dry run](#cost-dry-run)
- [Risks and open questions](#risks-and-open-questions)
- [Glossary additions](#glossary-additions)
- [To-do list (deferred items)](#to-do-list-deferred-items)

## Progress

Checked on 15 December 2026 against the local repo (branch `main`) and the README's Phase 2 progress table. Steps 2.1 to 2.5 are done. In step 2.6, the pipeline has run once end to end with nobody at the keyboard, and the re-run check for duplicate rows is still to do.

| Step | Status | Evidence |
| --- | --- | --- |
| 2.1 Convert locally | **Done** | `code/scripts/zip_to_parquet.py` converts all 91 days of Q1 2016, and `code/test/test_zip_to_parquet.py` passes. |
| 2.2 Glue job | **Done** | `code/scripts/glue_convert_quarter.py` runs as the Glue job `drivestats-convert`. The full-quarter `ExecutionTime` is not yet recorded. |
| 2.3 Athena table | **Done** | `code/scripts/gen_drivestats_ddl.py` generates `code/athena_sql/07_create_drivestats.sql`, which creates the `drivestats` table with partition projection. The pruning scan sizes are not yet recorded. |
| 2.4 Lambda | **Done** | `code/scripts/check_and_ingest.py` is the `check_and_ingest` Lambda, and `code/test/test_check_and_ingest.py` passes. |
| 2.5 Schedule | **Done** | EventBridge Scheduler runs the Lambda weekly. It was set up in the AWS console. |
| 2.6 Gate test | **Mostly done** | Q1 2017 flowed from Backblaze to an Athena query result unattended. The re-run check for duplicate rows is still to do. |

**Repo snapshot**

- **Commits:** The Phase 2 work is committed and on GitHub, from `3dfbdc0` (local conversion) to `7ba23e1` (README update and the `drivestats` table DDL).
- **Since Phase 2:** Later commits on `main` hold the quarterly reliability report and Phase 3, the question page.

## Checklist by phase

Tick each item when it's done. Each step's title links to its details further down, and every step ends with a review.

### Phase 2: automate ingest

- **[2.1 Convert the data locally](#21-convert-script-run-locally)**
  - [x] Add `data/parquet/year=*/` and `*.swp` to `.gitignore`, because the full local run writes about 310 MB of Parquet files there.
  - [x] Convert all 91 days of Q1 2016 locally with `python code/scripts/zip_to_parquet.py --zip data_Q1_2016.zip --max-files 0 --no-upload`.
  - [x] Check that `failure` reads back as `int32` and every `smart_*` column as `double`.
  - [x] Commit the staged changes, then push `3dfbdc0` and the new commit to GitHub.
- **[2.2 Run the conversion as a Glue job](#22-same-script-as-a-glue-python-shell-job)**
  - [x] Upload the input ZIP to `raw/drivestats/` in S3 (Step 2).
  - [x] Upload `glue_convert_quarter.py` and `zip_to_parquet.py` to `scripts/` in S3 (Step 3).
  - [x] Create the IAM role `drivestats-glue-role` with its trust and permission policies (Step 4).
  - [x] Create the Glue job `drivestats-convert` (Step 5).
  - [x] Run a 2-day test and check the pandas and pyarrow versions in the log (Step 6).
  - [ ] Run the full quarter and record `ExecutionTime` for the cost table (Step 7).
  - [x] Commit `glue_convert_quarter.py` to Git.
- **[2.3 Create the partitioned Athena table](#23-partitioned-athena-table)**
  - [x] Create the `drivestats` table with partition projection.
  - [ ] Run the pruning queries and record how much data each one scans.
- **[2.4 Build the Lambda that checks for and downloads new quarters](#24-lambda-check-for-a-new-quarter-and-download-it)**
  - [x] Build the `check_and_ingest` Lambda function.
  - [x] Test that it reports "not yet" on a 404 and downloads a quarter that exists.
- **[2.5 Schedule the weekly check](#25-weekly-schedule)**
  - [x] Delete the `2016Q1` test done-marker and set `START_AFTER`.
  - [x] Create the schedule that runs the Lambda every Monday at 09:00 Sydney time.
- **[2.6 Run the end-to-end gate test](#26-end-to-end-gate-test)**
  - [x] Confirm that Q1 2017 flows from Backblaze to an Athena query result with nobody at the keyboard.
  - [ ] Confirm that re-running the pipeline adds no duplicate rows.

### Later phases

The details are in [Goal and scope](#goal-and-scope).

- **Phase 3**
  - [ ] Backfill every published quarter from 2013 to Q2 2026.
  - [ ] Map schema changes across quarters, as Backblaze adds and removes SMART columns.
  - [ ] Harden security with KMS keys, a TLS-only bucket policy and CloudTrail data logs.
- **Phases 3–4**
  - [ ] Add alerts for failed Lambda or Glue runs, and dashboards of failure rates and SMART trends.
- **Phase 4**
  - [ ] Rebuild every AWS resource as Terraform code.

## Goal and scope

Phase 2 removes every manual step from Phase 1: when Backblaze publishes a new quarter, AWS downloads it, converts it to partitioned Parquet and makes it queryable in Athena, with nobody at the keyboard.

**Exit gate:** a new quarter (Q1 2017 for the test) flows from Backblaze to an Athena query result unattended, and re-running the pipeline creates no duplicates.

| Item | What it means | When |
| --- | --- | --- |
| Weekly check for a new quarter, plus a manual trigger | EventBridge Scheduler runs a Lambda function every Monday at 09:00 Sydney time. The Lambda asks Backblaze whether the next quarter's ZIP exists (a 404 means not yet). You can also run the same check by hand. | Phase 2 · steps 2.4–2.5 |
| Download the quarter's ZIP into `raw/` | The Lambda streams the ZIP straight into `s3://<bucket>/raw/drivestats/` without changing it, so S3 keeps an exact copy of what Backblaze published. | Phase 2 · step 2.4 |
| Convert the ZIP to typed, partitioned Parquet | A Glue Python shell job reads each daily CSV in the ZIP, applies fixed column types (avoiding Phase 1's `HIVE_BAD_DATA` error), and writes one Parquet file per day under `curated/drivestats/year=YYYY/month=MM/`. | Phase 2 · steps 2.1–2.2 |
| Athena table with partition projection | One table, `drivestats`, covers every quarter loaded. New months are queryable as soon as their files land, with no crawler or repair command, and a query filtered by year and month reads only those folders. | Phase 2 · step 2.3 |
| Re-run safety (idempotency) | Each day always lands at the same S3 path, so a re-run overwrites rather than duplicates. A done-marker file per quarter tells the Lambda which quarters are finished. | Phase 2 · steps 2.2, 2.6 |
| One IAM role per service | The Lambda, the Glue job and the scheduler each run as their own role, allowed to touch only their own S3 folders and actions. No access keys appear in code. | Phase 2 · Security section |
| Backfill every quarter since 2013 | Load all published quarters (2013 to Q2 2026). Phase 2 loads only the test quarter (Q1 2016) and the gate quarter (Q1 2017). | Phase 3 |
| Map schema changes across quarters | Backblaze adds and removes SMART columns over the years. In Phase 2 a column missing from a quarter simply reads as NULL; a full column map comes later. | Phase 3 |
| Deeper security hardening | Customer-managed KMS encryption keys, a bucket policy that refuses non-TLS (unencrypted) connections, and CloudTrail logs of every S3 data access. | Phase 3 |
| Failure alerts and dashboards | A notification when a Lambda or Glue run fails, and charts of drive failure rates and SMART trends. | Phases 3–4 |
| Infrastructure as code (Terraform) | Rebuild every AWS resource from Terraform files instead of console clicks, so the whole setup can be recreated and reviewed like code. | Phase 4 |

Resources are created in the AWS console in this phase; Phase 4 rebuilds them as code. Each step ends with a review, and nothing is pushed to Git or created in AWS for the next step without your go-ahead.

## Key design decisions

Lambda handles the short, frequent jobs (check and download) and Glue handles the heavy one (convert), because a single quarter is too big for Lambda's disk.

| Decision | Chosen | Why | Rejected alternative |
| --- | --- | --- | --- |
| Who checks for a new quarter | Lambda, run weekly by EventBridge Scheduler | A check takes seconds; Lambda's free tier covers it | A Glue job on a schedule: billed at least 1 minute per run for a check that usually finds nothing |
| Who downloads the ZIP | Same Lambda, streaming straight into S3 | Streaming never touches local disk, so the 2.1 GB ZIP fits even though Lambda caps runs at 15 minutes and `/tmp` at 10,240 MB | Unzipping inside Lambda: Q2 2026 is 11.7 GB unzipped, over the `/tmp` limit |
| Who converts to Parquet | Glue Python shell job, 1 DPU | 1 DPU = 4 vCPU and 16 GB memory, enough to load one day's CSV (\~130 MB) at a time; plain Python, so the Phase 1 code carries over | Glue Spark: minimum 2 DPU and a new programming model, not needed at this size |
| What `raw/` keeps | The original ZIP, unchanged | Smallest copy (2.1 GB vs 11.7 GB) and an exact record of what was received | Unzipped CSV: 5× the storage, and Athena queries the Parquet anyway |
| How `curated/` is laid out | `year=YYYY/month=MM/YYYY-MM-DD.parquet` | Hive-style folders let Athena skip whole months (partition pruning) | One flat folder: every query scans every file |
| How Athena finds partitions | Partition projection | Athena computes folder paths from rules; no `MSCK REPAIR` or crawler after each load | Glue crawler: extra service, extra cost, extra step |
| How re-runs stay safe | Deterministic file names + one done-marker per quarter | A re-run overwrites the same keys instead of adding copies; the marker tells Lambda the quarter is finished | Appending files: re-runs duplicate rows |
| How column types stay consistent | Fixed type rules in code, not pandas guesses | Prevents the Phase 1 `HIVE_BAD_DATA` error (a column written as text in one file) | Letting pandas infer types per file |

The Lambda and Glue limits above are from AWS's documentation, linked under Sources at the end of the build steps.

## Architecture

**Before (Phase 1).** You downloaded, converted, uploaded and created tables by hand; the only code ran on your Mac.

*Diagram: Phase 1: every step ran by hand (Before · Phase 1 prototype, manual steps)*

**After (Phase 2).** Lambda and Glue (highlighted) replace every manual step, and S3 gains partitioned folders and done-markers.

*Diagram: Each new quarter flows to Athena with no manual steps (Phase 2 architecture · schedule to Athena, step numbers on each box)*

Once a week the Lambda checks the done-markers to find the next quarter, and tries to download it from Backblaze. If the file exists, the Lambda saves the ZIP to `raw/` and starts the Glue job. The job writes one Parquet file per day under `curated/`, then writes the done-marker, and Athena can query the new months straight away.

**What changes**

| Area | Before (Phase 1) | After (Phase 2) |
| --- | --- | --- |
| Trigger | You, by hand | EventBridge Scheduler, weekly |
| Download | Daily CSVs downloaded and uploaded by hand | Lambda streams the quarter ZIP to `raw/drivestats/` |
| Convert | `to_parquet.ipynb` on your Mac | Glue Python shell job running `zip_to_parquet.py` |
| S3 layout | Flat folders `2013/`, `curated_temp/` | `raw/drivestats/`, `curated/drivestats/year=YYYY/month=MM/`, `_manifests/drivestats/` |
| Athena | `smart_log`, `curated_temp`, no partitions | `drivestats` with partition projection |
| Re-runs | Not handled | Deterministic keys + done-markers |
| Access | Your own user | One scoped IAM role per service |

## Step-by-step build

Six steps, each runnable and testable on its own: the convert logic first (local, then in Glue), then the table, then the automation around it. Every step follows the same layout: **Why** (the problem the step solves), **Background** (the concepts behind it, with each new term defined where it first appears and collected in the Glossary), then **Build**, **Dry run**, **Test** and **Done when**.

### 2.1 Convert script, run locally

**Why**

Phase 1's notebook converted one CSV at a time and let pandas guess each column's type, so one file stored `failure` as text and Athena rejected the whole table with `HIVE_BAD_DATA`. Phase 2 needs one function that takes a whole quarter's ZIP (90–93 daily CSVs), applies the same types to every day, and writes each day to a fixed path. Running it on your Mac first is free and quick to debug; steps 2.2 onward only change where the bytes go.

**Background**

- **ZIP member:** one file inside a ZIP archive. Python's `zipfile` opens one member at a time, so only one day is in memory at once. For Q1 2016 that is about 15 MB of CSV (1.42 GB ÷ 91 days).
- **Schema:** the list of column names and their types. Here it is fixed in code (`CORE` plus the `smart_` rule) instead of being guessed per file.
- **Why `smart_*` columns become `double`:** a missing value is read as NaN (not a number). A NumPy `int64` column cannot hold NaN, while `float64` (Parquet `DOUBLE`) can, so every SMART column gets `float64` in every file.
- **Hive-style partitioning:** a folder naming convention from Apache Hive (an SQL engine for Hadoop) where each folder name holds a column value, such as `year=2016/month=01/`. Athena reads `year` and `month` from the folder names, so a query filtered on them can skip whole folders.
- **S3 key and deterministic key:** an S3 key is an object's full path inside a bucket. A deterministic key is computed only from the input (the day), so a re-run writes the same key and overwrites the file instead of adding a copy.
- **Optional targets:** `zip_to_parquet()` takes an optional local folder and an optional S3 prefix; `None` skips that target. Locally you can use both; Glue passes only the S3 prefix. The conversion logic is identical either way.

**Build (done):** `code/scripts/zip_to_parquet.py`, with paths and settings from `code/scripts/config.py`. This replaces the planned `code/glue/convert_quarter.py`. Instead of a `write` callback, `zip_to_parquet()` takes two optional targets: a local folder (`parquet_file_path`) and an S3 prefix (`s3_prefix`).

| Function | Job | Input → output |
| --- | --- | --- |
| `list_csv_files(zf)` | Daily CSV names in date order, skipping `__MACOSX` copies | open ZIP → sorted list |
| `read_csv_from_zip(zf, name)` | Step 2: read one member without extracting it | member name → DataFrame |
| `clean_column_names(df)` | Lowercase; runs of other characters → `_` (safety net for later quarters) | DataFrame → DataFrame |
| `fix_dtypes(df)` | Fixed types: `date` → DATE, `CORE_TYPES`, `smart_*` → float64, rest → string | DataFrame → DataFrame |
| `transform(df)` | Step 3: `clean_column_names`, then `fix_dtypes` | DataFrame → DataFrame |
| `partition_prefix(day)` | Deterministic relative key | `'2016-01-01'` → `'year=2016/month=01/2016-01-01.parquet'` |
| `to_parquet_bytes(df)` | Step 4: Parquet in memory (Snappy) | DataFrame → bytes |
| `save_local(out_dir, prefix, data)` | Optional local copy | bytes → file path |
| `upload_to_s3(s3, bucket, s3_prefix, prefix, data)` | Step 5: `put_object` | bytes → `s3://` URI |
| `zip_to_parquet(...)` | Loops over days, running steps 2–5 | ZIP → files; returns nothing yet |

**Still to do to finish 2.1** (repo changes, made only after your approval):

- [x] **Return the manifest.** `zip_to_parquet()` returns `{day: rows}`: step 2.2 writes it as the done-marker, and step 2.6 compares it with Athena.
- [x] **Accept an open file, not only a path.** The log line no longer calls `Path(zip_file_path).name`; a run on an open file returned the manifest.
- [x] **Make the module importable without `.env`.** `from config import …` sits inside `main()`; `bucket` defaults to `None`.
- [x] **Use the planned S3 prefix.** `CURATED_PREFIX` defaults to `curated/drivestats/`; S3 holds no stray objects under `curated/year=2016/`.
- [x] **Convert the full quarter locally** (91 days, `--max-files 0`), then run the tests.
- [x] **Tidy up:** debug `print` and commented-out PyArrow block removed; `pytest` in `requirements.txt`.

**Repo hygiene before the next commit**

- [x] Add `data/zip/` and `.claude/` to `.gitignore` (staged).
- [x] Commit `.env.example`, `CLAUDE.md`, `docs/phase2_plan.md` and `code/test/` (staged, not committed).
- [x] Fix `CLAUDE.md`'s path to `code/scripts/config.py`.
- [x] Push `3dfbdc0` and the follow-up commit after review.

**Dry run** for one ZIP member:

| Variable | Value |
| --- | --- |
| `name` | `'data_Q1_2016/2016-01-01.csv'` (folder prefix varies by quarter) |
| `day` | `'2016-01-01'` |
| `day[:4]`, `day[5:7]` | `'2016'`, `'01'` |
| key written | `year=2016/month=01/2016-01-01.parquet` |
| `manifest` after the loop body | `{'2016-01-01': <rows>}` |

**Test:** `pytest code/test -v` runs `code/test/test_zip_to_parquet.py` on the first day of `data/zip/data_Q1_2016.zip`, writing to a temporary folder that pytest deletes afterwards.

| Test | Checks |
| --- | --- |
| `test_parquet_not_corrupt` | `PAR1` magic bytes at both ends, a readable footer, more than 0 rows, every page decodes |
| `test_failure_count_matches_csv` | the day's `failure` total in Parquet equals the raw CSV's, read without the code under test |

The tests skip themselves if the ZIP is missing, and set a placeholder `DRIVE_BUCKET` so they run without `.env`.

**Done when:** all 91 days of Q1 2016 convert locally; both tests pass; `failure` reads back as `int32` and every `smart_*` column as `double`; `zip_to_parquet()` returns the manifest; and the code is pushed.

### 2.2 Same script as a Glue Python shell job

**Why**

The laptop run proves the logic, but the pipeline must run while your Mac is off, use credentials from an AWS role rather than your own, and read the ZIP straight from S3. A Glue job does all three and runs the same `zip_to_parquet()` function.

**Background**

- **AWS Glue:** AWS's managed ETL service (extract, transform, load). It offers Spark jobs for large distributed work and **Python shell** jobs, which run plain Python on one machine. This step uses a Python shell job.
- **DPU (Data Processing Unit):** Glue's unit of compute and billing. 1 DPU = 4 vCPU (virtual CPUs), 16 GB memory and 20 GB local disk, billed per second.
- **Job parameters:** values passed to each run (`--bucket`, `--quarter`) and read with `getResolvedOptions`, so the bucket name never sits in the code.
- **s3fs and ranged GETs:** `s3fs` makes an S3 object behave like a local file. `zipfile` first reads the archive's index at the end of the file, then each member; s3fs fetches only those byte ranges with ranged GET requests, so the whole ZIP is never copied to the job's disk.
- **Done-marker (manifest):** a small JSON file listing each day and its row count, written only after every day succeeds. If the job fails partway, there is no marker, and the Lambda in 2.4 treats the quarter as not done.
- **CloudWatch Logs:** AWS's log service. The job's `print()` output, including the library versions and the summary line, appears there.

**Build**

The Glue job reads the quarter's ZIP from `raw/drivestats/`, runs it through `zip_to_parquet()` and writes Parquet to `curated/drivestats/`. The steps use CloudShell so they can be repeated exactly; the console is used only for uploading files.

**Step 0: Code ready on your Mac.** Fixes 1–3 from step 2.1 must be in place, or the job fails at import. Save this entry script as `code/scripts/glue_convert_quarter.py`. It adds an optional `--max_files` parameter for a cheap 2-day test, and writes the done-marker only after a full run, so a test never marks the quarter as done.

```python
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
```

**Step 1: Set variables in CloudShell.** They last only for the session, so the bucket name never lands in a file or in Git.

```bash
export BUCKET=<your-bucket>          # same value as DRIVE_BUCKET in .env
export REGION=ap-southeast-2
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
```

**Step 2: Put the input ZIP in `raw/drivestats/`.** S3 console → your bucket → **Create folder** `raw`, then `drivestats` inside it → **Upload** `data/zip/data_Q1_2016.zip`. Then check it in CloudShell:

```bash
aws s3 ls s3://$BUCKET/raw/drivestats/
# expect: ... 270281914 data_Q1_2016.zip
```

**Step 3: Upload the two scripts to `scripts/`.** S3 console → **Create folder** `scripts` → **Upload** `code/scripts/glue_convert_quarter.py` and `code/scripts/zip_to_parquet.py`.

```bash
aws s3 ls s3://$BUCKET/scripts/
# expect both .py files
```

**Step 4: Create the Glue role.** A role has two parts: a **trust policy**, which says which service may use the role (Glue), and a **permission policy**, which says what the role may do.

```bash
# Trust policy: only the Glue service can assume this role
cat > glue-trust.json <<'EOF'
{"Version": "2012-10-17",
 "Statement": [{"Effect": "Allow",
                "Principal": {"Service": "glue.amazonaws.com"},
                "Action": "sts:AssumeRole"}]}
EOF
aws iam create-role --role-name drivestats-glue-role \
  --assume-role-policy-document file://glue-trust.json

# Permission policy: unquoted EOF so $BUCKET, $REGION and $ACCOUNT_ID expand
cat > glue-policy.json <<EOF
{"Version": "2012-10-17",
 "Statement": [
  {"Sid": "ReadInputAndScripts", "Effect": "Allow", "Action": "s3:GetObject",
   "Resource": ["arn:aws:s3:::$BUCKET/raw/drivestats/*",
                "arn:aws:s3:::$BUCKET/scripts/*"]},
  {"Sid": "WriteOutputs", "Effect": "Allow", "Action": "s3:PutObject",
   "Resource": ["arn:aws:s3:::$BUCKET/curated/drivestats/*",
                "arn:aws:s3:::$BUCKET/_manifests/drivestats/*"]},
  {"Sid": "ListInputFolders", "Effect": "Allow", "Action": "s3:ListBucket",
   "Resource": "arn:aws:s3:::$BUCKET",
   "Condition": {"StringLike": {"s3:prefix": ["raw/drivestats/*", "scripts/*"]}}},
  {"Sid": "WriteLogs", "Effect": "Allow",
   "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
   "Resource": "arn:aws:logs:$REGION:$ACCOUNT_ID:log-group:/aws-glue/*"}
 ]}
EOF
aws iam put-role-policy --role-name drivestats-glue-role \
  --policy-name drivestats-glue-access --policy-document file://glue-policy.json
```

In plain terms: `drivestats-glue-role` can be assumed only by AWS Glue (its trusted entity), and its inline policy `drivestats-glue-access` allows it to:

1. Get S3 objects from `raw/drivestats/` and `scripts/`.
2. Put S3 objects in `curated/drivestats/` and `_manifests/drivestats/`.
3. List object keys in `raw/drivestats/` and `scripts/` only.
4. Write the job's logs to CloudWatch under `/aws-glue/`.

Everything else, including delete, is denied.

`ListBucket`, limited to two folders, is there because without it S3 reports a missing file as "Access Denied" (403) instead of "Not Found" (404), which makes a wrong key hard to diagnose.

**Step 5: Create the job.**

```bash
aws glue create-job \
  --name drivestats-convert \
  --role drivestats-glue-role \
  --command "{\"Name\":\"pythonshell\",\"PythonVersion\":\"3.9\",\"ScriptLocation\":\"s3://$BUCKET/scripts/glue_convert_quarter.py\"}" \
  --max-capacity 1 \
  --timeout 60 \
  --max-retries 0 \
  --default-arguments "{\"library-set\":\"analytics\",\"--extra-py-files\":\"s3://$BUCKET/scripts/zip_to_parquet.py\"}"
```

| Setting | Meaning |
| --- | --- |
| `pythonshell`, `3.9` | Plain Python job (not Spark), Python 3.9 |
| `--max-capacity 1` | 1 DPU (allowed values are 0.0625 or 1) |
| `--timeout 60` | Stop after 60 minutes |
| `--max-retries 0` | A failure stays failed, so there are no hidden double runs |
| `library-set: analytics` | Pre-installs pandas, s3fs and other common libraries |
| `--extra-py-files` | Makes `zip_to_parquet.py` importable |

Leave the Glue version unset: it doesn't apply to Python shell jobs and is ignored.

**Step 6: Test run with 2 days.**

```bash
RUN_ID=$(aws glue start-job-run --job-name drivestats-convert \
  --arguments "{\"--bucket\":\"$BUCKET\",\"--quarter\":\"2016Q1\",\"--max_files\":\"2\"}" \
  --query JobRunId --output text)

# Re-run until the state is SUCCEEDED or FAILED
aws glue get-job-run --job-name drivestats-convert --run-id $RUN_ID \
  --query 'JobRun.[JobRunState,ExecutionTime,ErrorMessage]'
```

| Time | `JobRunState` | What's happening |
| --- | --- | --- |
| 0 s | `STARTING` | Glue starts a machine and installs `--extra-py-files` |
| \~1 min | `RUNNING` | Logs `pandas …, pyarrow …`; `max_files = 2` |
| \~2 min | `SUCCEEDED` | 2 files in `curated/drivestats/year=2016/month=01/`; no done-marker |

Check the output and the logs:

```bash
aws s3 ls s3://$BUCKET/curated/drivestats/ --recursive   # expect 2 .parquet files
aws logs tail /aws-glue/python-jobs/output --since 30m   # print() output
aws logs tail /aws-glue/python-jobs/error  --since 30m   # tracebacks, if FAILED
```

**Step 7: Full quarter.** Run Step 6 again without `"--max_files"`. Expect 91 files under `month=01` to `month=03`, the done-marker `_manifests/drivestats/2016Q1.json`, and an `ExecutionTime` in seconds for the cost table (DPU-hours = 1 × seconds ÷ 3600).

**Check the libraries first.** AWS lists pandas 1.4.2, s3fs and awswrangler in this library set; your laptop has pandas 3.1. PyArrow isn't in AWS's list, though awswrangler depends on it. Make the first run print `pandas.__version__` and `pyarrow.__version__`; if either is missing or too old, pin it with `--additional-python-modules`.

**Done when:** the 2-day test run shows SUCCEEDED with 2 files and no done-marker; the full run shows SUCCEEDED, with 91 files under `curated/drivestats/year=2016/month=01` to `month=03`; `_manifests/drivestats/2016Q1.json` lists every day; and `ExecutionTime` is recorded for the cost table.

### 2.3 Partitioned Athena table

**Why**

Athena needs a table definition to know where the files are and what their columns mean. Phase 1's tables each point at one flat folder, which is fine for two days of data but means every query reads every file. Athena bills per byte scanned, so as quarters accumulate, a query about one month should read only that month's folder.

**Background**

- **External table:** a table definition that points at files in S3. Athena keeps the definition in the **Glue Data Catalog** (AWS's shared list of databases and tables); dropping the table leaves the files untouched.
- **Partition:** a slice of a table's rows kept in its own folder, here one per year and month.
- **Partition projection:** Athena computes partition folder paths from rules in the table definition (year 2013–2030, month 01–12). The alternatives register each new folder in the catalog: running `MSCK REPAIR TABLE` (a Hive command that scans S3 for new partition folders) or a **Glue crawler** (a Glue service that scans S3 and records what it finds). Projection needs neither, so a new quarter is queryable as soon as its files land.
- **Partition pruning:** when a `WHERE year = … AND month = …` filter rules out partitions, Athena skips their folders, so less data is scanned and billed.

**Build:** `code/athena_sql/07_create_drivestats.sql`

```sql
CREATE EXTERNAL TABLE IF NOT EXISTS db_smart_logs.drivestats (
  `date`          DATE,
  serial_number   STRING,
  model           STRING,
  capacity_bytes  BIGINT,
  failure         INT
  -- add the SMART columns you analyse, e.g. smart_5_raw DOUBLE
)
PARTITIONED BY (year INT, month INT)
STORED AS PARQUET
LOCATION 's3://${DRIVE_BUCKET}/curated/drivestats/'
TBLPROPERTIES (
  'projection.enabled'        = 'true',
  'projection.year.type'      = 'integer',
  'projection.year.range'     = '2013,2030',
  'projection.month.type'     = 'integer',
  'projection.month.range'    = '1,12',
  'projection.month.digits'   = '2',
  'storage.location.template' = 's3://${DRIVE_BUCKET}/curated/drivestats/year=${year}/month=${month}/'
);
```

- `${DRIVE_BUCKET}` is your placeholder, filled by `run_sql.py`. `${year}` and `${month}` are Athena's own and must stay as written; `run_sql.py` replaces only `${DRIVE_BUCKET}`.
- `year` and `month` are not stored inside the Parquet files; Athena reads them from the folder names.
- Parquet columns match by name, so a SMART column missing from an older quarter simply reads as NULL.

**Measure pruning** (`08_pruning_compare.sql`): run the same query with and without the filter, and record data scanned for each.

```sql
SELECT model, COUNT(*) AS drive_days, SUM(failure) AS failures
FROM   drivestats
WHERE  year = 2016 AND month = 1          -- remove this line for the second run
GROUP  BY model
ORDER  BY failures DESC;
```

**Done when:** both queries return results, and the filtered run scans roughly one third of the unfiltered one (1 month of a 3-month quarter). That ratio becomes the next README result.

### 2.4 Lambda: check for a new quarter and download it

**Why**

Something has to notice that Backblaze has published a new quarter and fetch it. That check runs often, takes seconds and usually finds nothing, which suits Lambda: it is billed per run and covered by the free tier. The download is one long stream, which fits Lambda's 15-minute limit as long as the file never touches local disk.

**Background**

- **Lambda function:** code AWS runs in response to an event (a schedule, a test, a CLI call), billed per request and per GB-second (memory × run time), and capped at 15 minutes per run.
- **Event:** the JSON input a run receives. This function reads one optional key, `quarter`. Without it, the function works out the next quarter itself; with it, the function fetches that quarter. That is how the manual trigger in 2.5 works.
- **Execution role:** the IAM (Identity and Access Management) role the function runs as. AWS gives the function short-lived credentials for that role, so there are no access keys in the code.
- **Environment variables:** settings attached to the function (`DRIVE_BUCKET`, `GLUE_JOB`, `START_AFTER`), the Lambda equivalent of your `.env` file.
- **HTTP 404:** the "not found" status a web server returns for a missing file. Here it means the quarter is not published yet, a normal result rather than an error.
- **Streaming and multipart upload:** `upload_fileobj` reads the HTTP response in chunks (8 MB by default) and sends each as one part of an S3 multipart upload, so the file never sits whole in memory or on disk. Q1 2017's 338.8 MB ZIP is about 43 parts.

**Build:** `code/lambda/check_and_ingest.py`, Python runtime, standard library plus boto3 (both included in Lambda), memory 512 MB, timeout 15 minutes.

```python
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
```

Environment variables: `DRIVE_BUCKET`, `GLUE_JOB`, and `START_AFTER` (the quarter just before the first one to ingest).

**Dry run of `next_quarter`:**

| `q` | `year`, `n` | `year + n // 4` | `n % 4 + 1` | Result |
| --- | --- | --- | --- | --- |
| `'2026Q1'` | 2026, 1 | 2026 | 2 | `'2026Q2'` |
| `'2026Q2'` | 2026, 2 | 2026 | 3 | `'2026Q3'` |
| `'2026Q4'` | 2026, 4 | 2027 | 1 | `'2027Q1'` |

`max()` on strings works here because `YYYYQn` sorts in time order. Comparing `'2026Q2'` with `'2026Q1'`, the last character decides.

**Tests:** invoke manually from the console's Test tab.

| Test event | Setup | Expected return |
| --- | --- | --- |
| `{"quarter": "2099Q1"}` | none | `{"quarter": "2099Q1", "status": "not published yet"}` |
| `{"quarter": "2016Q1"}` | 2016Q1 already converted in 2.2 | `{"quarter": "2016Q1", "status": "ingested", "glue_run": "jr_…"}`; the Glue run overwrites the same 92 files, an early check of re-run safety |

**Done when:** the 404 path returns cleanly; the download path stores the ZIP in `raw/drivestats/` and starts a Glue run; the Lambda log shows the download's duration, which must stay well under 15 minutes.

### 2.5 Weekly schedule

**Why**

Steps 2.1–2.4 still need you to start each run. A schedule removes you from the loop: the Lambda runs every Monday whether or not anyone is watching. You can still run it by hand at any time, as shown below.

**Background**

- **EventBridge Scheduler:** AWS's managed scheduling service. It invokes a target, here the Lambda, on a schedule; 14 million invocations a month are free.
- **Cron expression:** a schedule written as fields; AWS uses six: `minutes hours day-of-month month day-of-week year`. The name comes from Greek *chronos* (time).
- **Schedule time zone:** the schedule is set in `Australia/Sydney`, so 09:00 means Sydney time.
- **Scheduler role:** the IAM role the scheduler uses to call the Lambda, allowed only `lambda:InvokeFunction` on that one function.

**Build:** a schedule `drivestats-weekly` with expression `cron(0 9 ? * MON *)`, time zone Australia/Sydney, target the Lambda, and a scheduler role allowed only `lambda:InvokeFunction` on that function.

**Dry run:** `0 9 ? * MON *` means minute 0, hour 9, any day-of-month (`?`), every month, Mondays, every year. The next runs would be Monday 9, 16 and 23 November 2026 at 09:00 Sydney time.

**Manual trigger.** A scheduled run and a manual run call the same function with the same kind of event, so they behave identically.

- Console: Lambda → `check_and_ingest` → Test tab, event `{}` (next quarter) or `{"quarter": "2017Q1"}` (a specific quarter).
- CloudShell:

```bash
aws lambda invoke --function-name check_and_ingest \
  --cli-binary-format raw-in-base64-out \
  --payload '{"quarter": "2017Q1"}' out.json && cat out.json
```

To pause the automation without deleting it, set the schedule's state to Disabled; manual runs still work.

**Before enabling it:** delete the `2016Q1` test marker from step 2.2 and set `START_AFTER=2016Q4`. Otherwise `last_done()` returns `2016Q1`, and the first scheduled run fetches 2016Q2 instead of the gate quarter, 2017Q1.

**Done when:** the schedule shows enabled, and its first run appears in the Lambda logs.

### 2.6 End-to-end gate test

**Why**

Each step so far was tested on its own. The gate test checks the whole chain with nobody touching it, then checks that running it again changes nothing. It uses Q1 2017 (338.8 MB ZIP, 1.74 GB unzipped, 91 days): the year after the test quarter, cheap to process, and new to the pipeline.

**Background**

- **Gate test:** a pass/fail check that decides whether a phase is finished; here it is the exit gate at the top of this doc.
- **Idempotent:** running an operation twice gives the same result as running it once. For this pipeline it means no duplicate rows after a re-run.

1. **Unattended run:** with `START_AFTER=2016Q4` and no markers (the 2016Q1 marker was deleted in 2.5), create a one-time schedule about 10 minutes ahead, or wait for Monday. Don't touch anything until it finishes.
2. **Verify each hop:**
   - Lambda log shows `ingested 2017Q1`
   - Glue run shows SUCCEEDED
   - `_manifests/drivestats/2017Q1.json` exists
   - Athena returns rows for `year = 2017 AND month BETWEEN 1 AND 3`
3. **Data check:** row counts per day in Athena match the manifest.

```sql
SELECT "date", COUNT(*) AS rows_in_athena
FROM   drivestats
WHERE  year = 2017 AND month BETWEEN 1 AND 3
GROUP  BY "date" ORDER BY "date";
```

4. **Re-run safety:**
   - Invoke the Lambda by hand with `{"quarter": "2017Q1"}`. It writes the same ZIP to the same key and runs the Glue job again. Afterwards, `SELECT COUNT(*)` for 2017 must be unchanged, and the manifest must list the same row counts.
   - Don't invoke it with `{}` here: 2017Q1 is marked done, so it would fetch 2017Q2, which Backblaze has already published.
5. **Disable the schedule** once the checks pass. With 2017Q1 marked done, each Monday run would otherwise backfill the next quarter (2017Q2, 2017Q3, …); backfilling is Phase 3 work.
6. **Record for the README:** the architecture diagram, Lambda download time, Glue run time and DPU-hours, the pruning ratio from 2.3, and the cost.

**Phase 2 done when** all four checks pass and you've reviewed the README update.

Sources: [Lambda quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html) · [Glue Python shell jobs](https://docs.aws.amazon.com/glue/latest/dg/add-job-python.html) · [Athena partition projection](https://docs.aws.amazon.com/athena/latest/ug/partition-projection-kinesis-firehose-example-choosing-partition-keys.html) · [EventBridge pricing](https://aws.amazon.com/eventbridge/pricing/) · [Backblaze Drive Stats downloads](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data)

## Security in Phase 2

Each service gets its own role that can touch only its own folders, and no secret or account-identifying value appears in code or Git.

| Role | Used by | Allowed | Not allowed |
| --- | --- | --- | --- |
| `drivestats-lambda-role` | Lambda | `s3:PutObject` on `raw/drivestats/*`; `s3:ListBucket` on `_manifests/drivestats/`; `glue:StartJobRun` on the one job; write its own logs | Reading or deleting `curated/`; starting any other job |
| `drivestats-glue-role` | Glue job | `s3:GetObject` on `raw/drivestats/*` and `scripts/*`; `s3:PutObject` on `curated/drivestats/*` and `_manifests/drivestats/*`; `s3:ListBucket` limited to those two input folders (so a missing file reports 404, not 403); write its own logs | Writing to `raw/`; deleting anything |
| `drivestats-scheduler-role` | EventBridge Scheduler | `lambda:InvokeFunction` on the one function | Everything else |

Policy for the Lambda role, as an example. `<bucket>`, `<region>`, `<account-id>` and the job name are placeholders, so keep the real file out of Git or substitute the values at deploy time:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": "s3:PutObject",
     "Resource": "arn:aws:s3:::<bucket>/raw/drivestats/*"},
    {"Effect": "Allow", "Action": "s3:ListBucket",
     "Resource": "arn:aws:s3:::<bucket>",
     "Condition": {"StringLike": {"s3:prefix": "_manifests/drivestats/*"}}},
    {"Effect": "Allow", "Action": "glue:StartJobRun",
     "Resource": "arn:aws:glue:<region>:<account-id>:job/drivestats-convert"}
  ]
}
```

Logging permissions come from attaching AWS's managed `AWSLambdaBasicExecutionRole`.

**Also in this phase**

- The bucket name is passed as an environment variable (Lambda) or job parameter (Glue), never hard-coded, which matches the `.env` approach from Phase 1.
- Keep S3 Block Public Access on, and confirm it in the console (it's on the to-do list).
- Run `git add --dry-run .` and a secret scan before every push.

**Deferred to Phase 3:** customer-managed KMS keys, a bucket policy that denies non-TLS access, CloudTrail data events, and an alert when a job fails.

## Cost dry run

Phase 2 should cost about USD 0.47 in its first month (test quarter Q1 2016 plus gate quarter Q1 2017), then about USD 0.03 a month for storage while the schedule is disabled. GST is added on top and isn't covered by credits.

| Item | Calculation | Cost (USD) |
| --- | --- | --- |
| Glue, Q1 2016 test run (2.2) | 1 DPU × 0.25 h (assumed) × $0.44 per DPU-hour | 0.11 |
| Glue, Q1 2016 run from the Lambda test (2.4) | same | 0.11 |
| Glue, Q1 2017 gate run (2.6) | same | 0.11 |
| Glue, Q1 2017 re-run check (2.6) | same | 0.11 |
| S3 storage, Q1 2016 | (0.27 GB ZIP + 1.42 GB ÷ 7 ≈ 0.20 GB Parquet) × $0.025 per GB-month | 0.012 per month |
| S3 storage, Q1 2017 | (0.34 GB ZIP + 1.74 GB ÷ 7 ≈ 0.25 GB Parquet) × $0.025 | 0.015 per month |
| S3 requests | ≈ 366 day files + 4 markers + ≈ 154 multipart parts (8 MB) ≈ 524 × $0.005 per 1,000 | ≈ 0.003 |
| Lambda | a few runs, each well under the free tier (400,000 GB-s a month) | 0 |
| EventBridge Scheduler | 4–5 invocations a month | 0 (free tier: 14 million a month) |
| Athena | 30 test queries, each billed at the 10 MB minimum = 0.0003 TB × $5 | ≈ 0.002 |
| **First month** | 0.44 + 0.012 + 0.015 + 0.003 + 0.002 | **≈ 0.47** |
| **After that** | storage only | **≈ 0.03 per month** |

**Assumptions**

- File sizes are from Backblaze's download page.
- Glue run time is a guess until step 2.2 measures it. Each extra quarter-hour adds about USD 0.11 per run.
- The Glue and Athena rates are AWS's US example prices; Sydney's may differ.
- The Parquet size uses Phase 1's 7× ratio, measured on one day of 2013 data.
- Glue's ranged GET requests on the ZIP aren't counted; they should be well under a cent.
- For comparison, the earlier plan (Q1 2016 test, Q2 2026 gate) came to about USD 0.43, then 0.10 a month.

Sources: [AWS Glue pricing](https://aws.amazon.com/glue/pricing/) · [Amazon Athena pricing](https://aws.amazon.com/athena/pricing/) · [AWS Lambda pricing](https://aws.amazon.com/lambda/pricing/) · [EventBridge pricing](https://aws.amazon.com/eventbridge/pricing/) · [S3 pricing by region](https://www.enterprisestorageforum.com/cloud/aws-s3-pricing/)

## Risks and open questions

The biggest unknowns are Glue's older Python libraries and how long the Lambda download takes; both get tested in the first run of their step, before anything depends on them.

| Risk | Effect | How we find out | Fallback |
| --- | --- | --- | --- |
| Glue's library set is older than your laptop's (Python 3.9, pandas 1.4.2 vs pandas 3.1) | Code that works locally fails in Glue | First Glue run in 2.2 prints the versions | Pin versions with `--additional-python-modules`, or keep the code to features both versions have |
| PyArrow isn't in AWS's listed library set | `to_parquet` fails | Same first run | Add `pyarrow` through `--additional-python-modules` |
| Lambda download nears the 15-minute cap | Upload cut off, run fails | Lambda log in 2.4 shows the duration | Move the download into the Glue job; check first that the job can reach the internet |
| Backblaze changes its file naming or URL | Every check returns "not published" for ever | Weekly result is still "not published" two months after a quarter ends | Phase 3 alert; update `BASE` and the name pattern |
| Columns differ between quarters | Newer columns missing in older data | Columns read as NULL (by-name matching) | Full schema mapping in Phase 3 |
| Test marker left behind | Schedule starts backfilling old quarters | Lambda returns an old quarter | Delete test markers before 2.5 (in the steps) |
| Schedule left enabled after the gate test | Backfills 2017Q2, 2017Q3, … one quarter a week, each adding a Glue run and storage | New markers appear in \_manifests/drivestats/ | Disable the schedule at the end of 2.6 (in the steps) |
| AWS steers users away from Glue Python shell jobs | Python 3.6 shell support ended on 1 March 2026; if 3.9 follows, the convert step must move | AWS's Python shell migration guide and Glue release notes | Run zip\_to\_parquet() in a Lambda container image or a Glue Spark job, following AWS's migration guide |

**Decisions (confirmed 4 November 2026)**

| Question | Decision |
| --- | --- |
| Schedule | Weekly, Monday 09:00 Sydney time, plus a manual trigger (2.5) |
| Test quarter (2.1–2.2) | Q1 2016: the smallest quarterly file (270.3 MB ZIP, 1.42 GB unzipped, 91 days). The 2013 file is smaller (81.2 MB) but annual, so it doesn't match the `data_Qn_YYYY.zip` pattern the pipeline uses |
| Gate quarter (2.6) | Q1 2017, the year after the test quarter (338.8 MB ZIP, 1.74 GB unzipped, 91 days) |
| Phase 1 tables | Keep `smart_log` and `curated_temp` for now |

## Glossary additions

New terms in Phase 2, plus ones from recent sessions, ready to merge into the main glossary in the Phase 1 doc.

| Term | Stands for | What it means in this project |
| --- | --- | --- |
| `.gitignore` | — | List of path patterns Git never adds (`.env`, `.venv/`, `.DS_Store`) |
| ARN | Amazon Resource Name | Unique ID of an AWS resource, used in IAM policies (`arn:aws:glue:…:job/drivestats-convert`) |
| Callback | — | A function passed as an argument, like a C function pointer. An early draft used one; `zip_to_parquet()` takes optional targets instead |
| CloudWatch Logs | — | AWS's log service; holds Lambda and Glue `print()` output |
| Cron expression | from Greek *chronos* (time) | Six fields (`minutes hours day-of-month month day-of-week year`) that define when the schedule fires |
| Done-marker (manifest) | — | Small JSON file written last by the Glue job; its presence means a quarter finished |
| DPU | Data Processing Unit | Glue's compute and billing unit: 4 vCPU, 16 GB memory, 20 GB disk |
| Environment variable | — | Setting attached to a Lambda function, like a `.env` entry |
| ETL | Extract, transform, load | Reading data, reshaping it, and writing it somewhere queryable; what Glue is built for |
| Event | — | The JSON input a Lambda run receives; `{"quarter": "2017Q1"}` forces a quarter |
| EventBridge Scheduler | — | AWS's managed cron; invokes the Lambda weekly |
| Execution role | — | The IAM role a Lambda or Glue job runs as; replaces access keys in code |
| External table | — | Table definition pointing at files in S3; dropping it leaves the files |
| Gate test | — | Pass/fail check that decides whether a phase is finished |
| GB-second | — | Lambda billing unit: memory in GB × run time in seconds |
| Glue crawler | — | Glue service that scans S3 and records tables and partitions; not used here |
| Glue Data Catalog | — | AWS's shared list of databases and tables that Athena reads |
| Hive-style partitioning | after Apache Hive | Folder names hold column values (`year=2016/month=01/`) |
| HTTP 404 | — | "Not found" status; here it means a quarter isn't published yet |
| IAM | Identity and Access Management | AWS service for users, roles and permission policies |
| Idempotent | — | Running it twice gives the same result as running it once; no duplicate rows |
| JMESPath | JSON Matching Expression Paths | Query language behind the AWS CLI's `--query` option |
| Lambda | — | AWS's serverless functions; runs code per event, up to 15 minutes |
| MSCK REPAIR TABLE | MSCK = metastore check | Hive command that scans S3 for new partition folders; partition projection replaces it |
| Multipart upload | — | S3 upload split into parts; lets a stream of unknown length go straight to S3 |
| NaN | Not a number | Marker for a missing float value; why SMART columns are `double` |
| PAT | Personal access token | GitHub token used in place of a password for HTTPS Git operations |
| Partition | — | Slice of a table's rows kept in its own folder (one per year and month) |
| Partition projection | — | Athena computes partition locations from table rules instead of looking them up |
| Partition pruning | — | Skipping partitions that a `WHERE` filter rules out, so less data is scanned |
| PyArrow | Python + Apache Arrow | Python library that reads and writes Parquet and Arrow data; pandas uses it for `to_parquet` |
| Python shell job | — | Glue job type that runs plain Python on 0.0625 or 1 DPU |
| Ranged GET | — | HTTP request for part of a file; lets `zipfile` read a ZIP in S3 without downloading it |
| S3 key | — | An object's full path inside a bucket; deterministic keys make re-runs overwrite |
| s3fs | S3 filesystem | Python library that makes an S3 object behave like a local file |
| Schema | — | Column names and their types |
| SSH key | Secure Shell | Key pair for Git over SSH: the private key stays on your Mac, the public key goes on GitHub |
| vCPU | Virtual CPU | A share of a physical CPU that AWS allocates to a job |
| ZIP member | — | One file inside a ZIP archive; read one at a time to keep memory low |

## To-do list (deferred items)

The 20 items left over from Phase 1 and recent sessions, carried over from the project's `pending-changes.md`. Priority is blank for you to set.

| # | Item | Area | Priority |
| --- | --- | --- | --- |
| 1 | Fix `git push` sign-in: GitHub CLI login, a fine-grained token, or an SSH key | Repo |  |
| 2 | Create `.env.example` with `DRIVE_BUCKET=<your-bucket-name>` | Repo |  |
| 3 | Decide on `code/t.parquet` (looks like a test file) | Repo |  |
| 4 | Delete `.git/stale-index-lock` and `.git/stale-gitignore.bak` | Repo |  |
| 5 | Add a newline at the end of `.gitignore` | Repo |  |
| 6 | README: `data/` is now committed; fix its label and drop `see_data.ipynb` from the layout | README |  |
| 7 | README: use the real folder names (`2013/`, `curated_temp/`) or rename them to `raw/`, `curated/` | README |  |
| 8 | README: add the `.env` setup step to How to reproduce | README |  |
| 9 | README: fill in `<N>`, `<quarter>` and your own lesson learned | README |  |
| 10 | README: reword the Catalog row ("stores the table definitions Athena creates") | README |  |
| 11 | README: optional draw.io architecture image with AWS icons | README |  |
| 12 | `01_create_db_smart_logs.sql`: change to `CREATE DATABASE IF NOT EXISTS` | SQL |  |
| 13 | Put `run_sql.py` in `code/scripts/` (draft saved in the project) | Code |  |
| 14 | `see_data.ipynb`: relative path instead of `/Users/…` (ignored by Git for now) | Code |  |
| 15 | Confirm S3 Block Public Access is on for the bucket | Security |  |
| 16 | Optional: `gitleaks` secret scan before each commit | Security |  |
| 17 | Download Athena query history (Recent queries → Download CSV); it keeps only 45 days | Records |  |
| 18 | Merge this doc's glossary additions into the Phase 1 doc | Docs |  |
| 19 | Phase 1 doc: fill the CSV-vs-Parquet table with your results | Docs |  |
| 20 | Phase 3 idea: `drive_type` column (HDD or SSD) derived from model names | Analysis |  |

Item 17 has a deadline: your first queries ran around 1–2 November, so download the history by Dec 15, 2026.
