# Drive Reliability Data Lake on AWS with AI Analysis by Claude

A serverless data lake on AWS that turns Backblaze's public drive telemetry
(daily SMART snapshots of HDDs and SSDs, one row per drive per day) into queryable
tables, and uses Claude, Anthropic's large language model (LLM), to explain the data in
plain English. Each quarter, Athena computes the reliability figures, and Claude writes a
reliability report that uses only those figures. The project also measures how storage
format and partitioning affect query cost and speed.

**SMART** (Self-Monitoring, Analysis and Reporting Technology) is a monitoring system
built into hard drives and SSDs. Each drive keeps counters for its own health, such as
reallocated sectors (bad spots remapped to spares), read errors, power-on hours and
temperature. Each counter is reported as a raw value and a normalized score from the
vendor. It is used to spot drives that are wearing out, so they can be replaced before
they fail and lose data. In this dataset each SMART attribute is a pair of columns,
`smart_<id>_raw` and `smart_<id>_normalized`. Their meanings are in
[docs/smart_attributes.csv](docs/smart_attributes.csv).

Backblaze publishes daily health data for 300,000+ drives. This project builds the
pipeline a data team would use to answer questions such as *which drive models fail
most often?*, and uses an LLM to turn the answers into plain-English reports. It starts
with the smallest version that works end to end, then adds automation, security and
infrastructure as code in later phases.

## How AI is used

| Use | What the AI does | What keeps it reliable | Status |
| --- | --- | --- | --- |
| Quarterly report | From the figures that Athena computes, Claude writes a reliability report for the quarter. | The prompt allows only numbers from the figures, and the figures are saved next to the report so that every number can be checked. | Done |
| Questions in plain English | From a question that the user types, Claude writes an Athena SQL query, and after Athena runs it, Claude answers from the result rows. | The SQL must pass three guards before it runs: a SQL validator, a 1 GB scan cap per query and an IAM role that can only read the drive data. | Phase 3, in progress |

## Output: quarterly drive reliability report

**Read the sample report: [data/sample_reports/2025Q1.md](data/sample_reports/2025Q1.md)**

The report is the end product of the pipeline. It covers one quarter of drive data and
answers four questions: how many drives failed, which models failed most often, how
failures changed month by month, and which SMART attributes warned of a failure. An
excerpt from the Q1 2025 report:

> The facts cover 27,799,986 drive-days over 90 days, with an average of 308,889 drives
> per day. There were 1,067 drive failures, giving an annualised failure rate (AFR) of
> 1.4 failures per 100 drive-years for the quarter.
>
> | Model | Drive-days | Failures | AFR (%) |
> |---|---|---|---|
> | ST12000NM0007 | 92,483 | 24 | 9.47 |
> | ST14000NM0138 | 117,692 | 22 | 6.82 |
> | HGST HUH721212ALN604 | 911,546 | 124 | 4.97 |

**Where it came from.** Every number in the report was computed by Athena, and a
Claude model wrote the text around those numbers.

1. The ingest pipeline loaded Backblaze's Q1 2025 data into S3 as partitioned Parquet
   (see [Ingest pipeline: from Backblaze to Athena](#ingest-pipeline-from-backblaze-to-athena)).
2. `code/scripts/drive_report.py` ran four SQL queries in Athena
   (`code/athena_sql/10` to `13`) for totals, failure rate by model, failures by month
   and SMART warning signs.
3. The query results were saved as
   [data/sample_reports/2025Q1_facts.json](data/sample_reports/2025Q1_facts.json).
   Every number in the report can be checked against this file.
4. Claude Haiku 5.5 wrote the report from those facts through the Claude API. Its rules
   forbid calculating, estimating or rounding any number that is not in the facts, and
   forbid claiming why a model fails.
5. The report and its facts were saved to S3 under `reports/drivestats/`, and copied
   into `data/sample_reports/` for this repository.

How it works and how to run it are in
[Quarterly reliability report](#quarterly-reliability-report).

## Contents

- [How AI is used](#how-ai-is-used)
- [Output: quarterly drive reliability report](#output-quarterly-drive-reliability-report)
- [Architecture](#architecture)
  - [Ingest pipeline: from Backblaze to Athena](#ingest-pipeline-from-backblaze-to-athena)
  - [Quarterly reliability report](#quarterly-reliability-report)
- [Development phases](#development-phases)
  - [Phase 2: automated ingest (ongoing)](#phase-2-automated-ingest-ongoing)
    - [Background and goals](#background-and-goals)
    - [Progress](#progress)
    - [Experiment: query performance with and without partitioning](#experiment-query-performance-with-and-without-partitioning)
  - [Phase 1: prototype (done)](#phase-1-prototype-done)
    - [Background and goals](#background-and-goals-1)
    - [Architecture](#architecture-1)
    - [What I built](#what-i-built)
    - [Results: CSV vs Parquet](#results-csv-vs-parquet)
    - [Lessons learned](#lessons-learned)
    - [How to reproduce Phase 1](#how-to-reproduce-phase-1)
- [Roadmap](#roadmap)
- [Repository layout](#repository-layout)
- [Python environment setup](#python-environment-setup)
- [Data source](#data-source)

## Architecture

The system has two parts. The ingest pipeline loads each new quarter of Backblaze data into Athena, and the quarterly reliability report turns that data into a written report.

### Ingest pipeline: from Backblaze to Athena

When Backblaze publishes a new quarter, AWS downloads it, converts it to partitioned
Parquet and makes it queryable in Athena, with nobody at the keyboard.

```mermaid
flowchart LR
    A[EventBridge Scheduler<br/>weekly, Monday 09:00 Sydney] --> B[Lambda<br/>check_and_ingest]
    W[Backblaze Drive Stats<br/>quarter ZIP] -->|HTTP download| B
    B -->|streams ZIP unchanged| C[(S3<br/>raw/drivestats/)]
    B -->|starts| D[Glue Python shell job<br/>glue_convert_quarter.py]
    C --> D
    D -->|one Parquet file per day| E[(S3<br/>curated/drivestats/<br/>year=YYYY/month=MM/)]
    D -->|done-marker per quarter| F[(S3<br/>_manifests/drivestats/)]
    F -.->|which quarter is next| B
    E --> G[Athena table drivestats<br/>partition projection]
```

| Component | Role |
| --- | --- |
| EventBridge Scheduler | The scheduler runs the Lambda every Monday at 09:00 Sydney time. The Lambda can also be run by hand. |
| Lambda `check_and_ingest` | The Lambda works out the next quarter from the done-markers and asks Backblaze for its ZIP. A 404 response means the quarter is not published yet. If the ZIP exists, the Lambda streams it to `raw/drivestats/` and starts the Glue job. |
| Glue job `drivestats-convert` | The Glue job reads the ZIP straight from S3 and writes one Parquet file per day with fixed column types. It writes the done-marker last, after every day has succeeded. |
| S3 `curated/drivestats/` | This folder holds one Parquet file per day, stored as `year=YYYY/month=MM/YYYY-MM-DD.parquet`. Each day always lands at the same key, so a re-run overwrites the file instead of adding a duplicate. |
| Athena `drivestats` | This table makes the Parquet output queryable through Athena. Every SMART column has a comment that says what it measures. |

Loaded so far: Q1 2025 (90 days, about 309,000 drives a day).

### Quarterly reliability report

The report turns one loaded quarter into a short written analysis. Athena computes
every number, and a Claude model only writes about those numbers. The model never sees
drive-level rows and has no access to Athena or S3.

```mermaid
flowchart LR
    A[run_report.py<br/>or Streamlit app] --> B[drive_report.py<br/>make_report]
    B -->|4 SQL queries| C[Athena table<br/>drivestats]
    C -->|aggregate rows| D[facts JSON]
    D --> E[prompt:<br/>facts + SMART glossary]
    E -->|LLM_PROVIDER| F[Claude<br/>Claude API or Bedrock]
    F --> G[(S3<br/>reports/drivestats/<br/>2025Q1.md + facts)]
```

| Part | Role |
| --- | --- |
| `code/athena_sql/10` to `13` | These four queries compute the facts for one quarter. They return the totals, the 20 models with the highest failure rate, failures by month, and how often five SMART warning signs are non-zero on failure days compared with other days. |
| `code/scripts/drive_report.py` | This module runs the queries, builds the prompt and calls the model. It has no UI code and does not import `config`, so it can move to a Lambda later. |
| `code/scripts/run_report.py` | This command-line script makes the report for one quarter and saves it to S3. With `--no-save` it only prints the report. |
| `code/app/streamlit_app.py` | This local web app lists the loaded quarters, shows saved reports and generates new ones. |
| `docs/smart_attributes.csv` | This file supplies the plain-language meaning of each SMART attribute, which is sent to the model as a glossary. |

The model's rules are in `SYSTEM_RULES` in `drive_report.py`. The most important rule
is that the report may only use numbers that appear in the facts. The facts are saved
next to every report, so any number can be checked.

**Model provider.** `LLM_PROVIDER` in `.env` chooses where the model runs. With
`anthropic` the report uses the Claude API, and with `bedrock` it uses Amazon Bedrock.
The sample report was made with the Claude API, because the Bedrock quota for this new
AWS account was still 0. Switching back to Bedrock needs no code change.

#### Run the report

1. Set the report settings in `.env` (see `.env.example`):
   ```
   LLM_PROVIDER=anthropic
   ANTHROPIC_API_KEY=<key from console.anthropic.com>
   ANTHROPIC_MODEL_ID=claude-haiku-5-5
   ATHENA_OUTPUT=s3://<your-bucket>/athena-results/
   ```
   For Bedrock, set `LLM_PROVIDER=bedrock` and `BEDROCK_MODEL_ID` instead.
2. From the project root, with `.venv` active, run one of these:
   ```bash
   python code/scripts/run_report.py --quarter 2025Q1 --no-save   # print only
   python code/scripts/run_report.py --quarter 2025Q1             # print and save to S3
   streamlit run code/app/streamlit_app.py                        # web app at localhost:8501
   ```

A report costs about one US cent in model tokens with Claude Haiku, plus a few Athena
queries over one quarter of data.

## Development phases

The project is built in phases. Each phase starts from what the previous phase delivered and ends with a review.

### Phase 2: automated ingest (ongoing)

#### Background and goals

Phase 1 proved the idea, but every step was manual: downloading the files, converting
them on a laptop, uploading them and creating the tables. Phase 2 removes every manual
step. When Backblaze publishes a new quarter, AWS downloads it, converts it to
partitioned Parquet and makes it queryable in Athena, with nobody at the keyboard.
Partitioning the data by year and month should also let a query read only the months
it needs.

Exit gate: a new quarter flows from Backblaze to an Athena query result unattended,
and re-running the pipeline creates no duplicates. The full plan is in
[docs/phase2_plan.md](docs/phase2_plan.md).

#### Progress

| Step | Status | Code |
| --- | --- | --- |
| 2.1 Convert a quarter ZIP to Parquet locally | Done | `code/scripts/zip_to_parquet.py`, `code/test/test_zip_to_parquet.py` |
| 2.2 Run the conversion as a Glue job | Done | `code/scripts/glue_convert_quarter.py` |
| 2.3 Partitioned Athena table | Done | `code/athena_sql/07_create_drivestats.sql`, generated by `code/scripts/gen_drivestats_ddl.py` |
| 2.4 Lambda that checks for and downloads new quarters | Done | `code/scripts/check_and_ingest.py`, `code/test/test_check_and_ingest.py` |
| 2.5 Weekly schedule | Done | EventBridge Scheduler, set up in the AWS console |
| 2.6 End-to-end gate test | Mostly done | The pipeline has run once end to end, unattended. The re-run check is still to do. |

**Next:** the re-run check for the gate test (2.6), which is low priority. Running the
Lambda again for the same quarter should add no rows, because each day is written to
the same S3 key.

#### Experiment: query performance with and without partitioning

**Background.** The `drivestats` table is partitioned by `year` and `month`. Each month
is stored in its own S3 folder, such as `year=2025/month=01/`. When a query filters on
these partition columns, Athena can go straight to the matching folders and skip the
rest. This experiment measures how much that helps. It runs the same question twice,
once without the partition filter and once with it, and compares the data scanned and
the run time.

**Method.** Both queries ask for failures per drive model in January 2025, and both
return the same rows. Query A filters on the `date` column only. Query B adds a filter
on the partition columns `year` and `month`. That is the only difference between them.
The queries are saved as `code/athena_sql/08_partition_test_date_only.sql` (A) and
`code/athena_sql/09_partition_test_with_partition.sql` (B).

```sql
-- A: January, filtered on the date column only
SELECT model, COUNT(*) AS drive_days, SUM(failure) AS failures
FROM   db_smart_logs.drivestats
WHERE  "date" BETWEEN DATE '2025-01-01' AND DATE '2025-01-31'
GROUP  BY model
ORDER  BY failures DESC;

-- B: same, plus the partition columns
SELECT model, COUNT(*) AS drive_days, SUM(failure) AS failures
FROM   db_smart_logs.drivestats
WHERE  year = 2025 AND month = 1
  AND  "date" BETWEEN DATE '2025-01-01' AND DATE '2025-01-31'
GROUP  BY model
ORDER  BY failures DESC;
```

Each query ran 4 times. The times come from the statistics that
`aws athena get-query-execution` returns, and the table shows the median of each.
AWS counts planning time as part of engine time, so execution time is engine time
minus planning time.

**Results.**

| Query | Data scanned | Planning | Execution | Run time (engine) |
| --- | --- | --- | --- | --- |
| A: `date` only | 264.83 KB | 285 ms | 577 ms | 862 ms |
| B: + `year`, `month` | 264.83 KB | 98 ms | 508 ms | 622 ms |

- **Overall, query B was 1.4× faster** than query A (862 ms → 622 ms median).
- **Most of the saving came from planning, and some from execution.** Planning is the
  step where Athena works out which S3 folders and files the query needs to read.
  With `year` and `month` in the filter, Athena picks a single folder, so planning was
  2.9× faster (285 ms → 98 ms). Without them, Athena has to consider every folder the
  table allows. Execution is the step where Athena reads the files and computes the
  result. It was about 12% faster (577 ms → 508 ms), most likely because query A opens
  and checks more files before skipping them. The data scanned was the same for both
  queries.
- **The cost was the same.** Both queries scanned less than Athena's 10 MB minimum
  per query, so each cost USD 0.00005.

**Sample command.** The timings were read with this AWS CLI command, using the query
execution ID from the Athena console's Recent queries tab:

```bash
aws athena get-query-execution --query-execution-id <query-execution-id> \
  --query 'QueryExecution.Statistics.[QueryPlanningTimeInMillis,EngineExecutionTimeInMillis,DataScannedInBytes]' \
  --output text
# example output: 126     621     271189  (planning ms, engine ms, bytes scanned)
```

### Phase 1: prototype (done)

#### Background and goals

Phase 1 built the smallest version that works end to end: daily CSV files in S3,
queried with Athena. Its goals were to learn the data, to prove that Athena can query
it in place, and to measure how much converting CSV to Parquet reduces the data each
query scans. Every step was manual: files were uploaded by hand, converted on a laptop
and queried as CSV and Parquet tables.

#### Architecture

```mermaid
flowchart LR
    A[Backblaze Drive Stats<br/>daily CSV files] -->|manual upload| B[(S3 raw/<br/>CSV)]
    B -->|local Python<br/>pandas + PyArrow| C[(S3 curated/<br/>Parquet)]
    B --> D[Glue Data Catalog<br/>table definitions]
    C --> D
    D --> E[Athena<br/>SQL queries]
```

| Layer | Service | Role |
| --- | --- | --- |
| Storage | Amazon S3 | The `raw/` folder keeps the original CSV files unchanged. The `curated/` folder holds the typed Parquet files. |
| Catalog | AWS Glue Data Catalog | The catalog stores the table definitions that Athena creates. Each table points at an S3 folder and applies its schema when the data is read (schema-on-read). |
| Query | Amazon Athena | Athena runs serverless SQL queries over the files in S3. It bills per byte scanned. |
| Transform | Python (pandas, PyArrow) | A local Python notebook converts the CSV files to Parquet. It sets every column's type explicitly. |

#### What I built

1. **Explored the data locally**: one row per drive per day; `failure = 1` marks a
   drive's last working day.
2. **Created an S3 bucket** with Block Public Access on, and uploaded
   `<N>` daily CSV files from `<quarter>` to `raw/`.
3. **Queried the raw CSV with Athena**: an external table over `raw/`, then failures
   per day and per drive model.
4. **Converted to Parquet** and created a second table over `curated/`.
5. **Verified both tables match** with an `EXCEPT` query that returns 0 rows when
   every CSV result also exists in Parquet.

#### Results: CSV vs Parquet

Same query, same answer, two storage formats:

| Table | Format | Size in S3 | Data scanned | Run time | Cost per query (USD) |
| --- | --- | --- | --- | --- | --- |
| `smart_log` | CSV | 3.9 MiB | 3.94 MB | 0.65 s | 0.00005 |
| `curated_temp` | Parquet (Snappy) | 567.7 KiB | 299.68 KB | 0.50 s | 0.00005 |

**Data scanned fell by about 13×** (3.94 MB → 299.68 KB) because Parquet stores each
column separately, so Athena reads only the columns the query uses instead of every
byte of every row.

Cost per query = max(bytes scanned, 10 MB) / 1 TB × USD 5 (Athena on-demand rate).
Both queries fall under Athena's 10 MB minimum, so at this sample size they cost the
same. The scan reduction becomes a cost reduction once each query reads more than 10 MB;
at the same 13× ratio, a CSV scan of 1 TB (USD 5) would be about 77 GB in Parquet
(about USD 0.38).

#### Lessons learned

- **Schema-on-read hides errors until query time.** A CSV table accepts any text;
  a bad value only shows up as NULL in results.
- **Parquet types must match across files.** One file wrote `failure` as a string
  (`BINARY`) instead of an integer, and Athena rejected the whole query with
  `HIVE_BAD_DATA`. Fix: cast columns explicitly before writing and check every
  file's schema with PyArrow.
- `<add your own>`

#### How to reproduce Phase 1

Prerequisites: an AWS account, the Python environment below, and the AWS CLI
(or AWS CloudShell).

1. Download a quarter from [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data)
   and keep a few daily CSV files in `data/csv/`.
2. Create an S3 bucket in `ap-southeast-2` and upload the CSV files to `raw/`.
3. In Athena, run `code/athena_sql/01` to `03` in order.
4. Run `code/scripts/to_parquet.ipynb` to write the Parquet files and upload them to S3.
5. Run `code/athena_sql/04` and `05`, then `06`; expect 0 rows.

Estimated cost for the prototype: under USD 0.30 (S3 storage plus a few dozen Athena queries).

## Roadmap

- [x] Phase 1: working prototype
- [x] Phase 2: automated ingest with EventBridge Scheduler, Lambda and a Glue job, with data partitioned by date
- [x] Quarterly reliability report written by Claude from Athena facts, with a command-line script and a Streamlit app
- [ ] Phase 3: questions in plain English. Claude turns a question into SQL, Athena runs it, and Claude answers from the result (in progress)
- [ ] Phase 4 (tentative, still being planned): full history, schema-change handling, least-privilege IAM, CloudWatch alerts
- [ ] Phase 5 (tentative, still being planned): Terraform for every resource, and a dashboard of failure rates and SMART trends

## Repository layout

```
drive_analysis/
├── README.md
├── CLAUDE.md                        # working rules and code conventions
├── requirements.txt                 # pinned Python packages (pip freeze)
├── .env.example                     # copy to .env, set DRIVE_BUCKET and the report settings
├── code/
│   ├── athena_sql/                  # run in Athena in this order
│   │   ├── 01_create_db_smart_logs.sql              # database db_smart_logs
│   │   ├── 02_create_ext_tbl_smart_log.sql          # Phase 1: CSV table over raw/
│   │   ├── 03_csv_sel_drv_fail.sql                  # Phase 1: failed drives, CSV table
│   │   ├── 04_create_ext_tbl_curated.sql            # Phase 1: Parquet table curated_temp
│   │   ├── 05_parq_sel_drv_fail.sql                 # Phase 1: same query, Parquet table
│   │   ├── 06_compare_failure_cnt_csv_parquet.sql   # Phase 1: EXCEPT check, expects 0 rows
│   │   ├── 07_create_drivestats.sql                 # Phase 2: partitioned drivestats table
│   │   ├── 08_partition_test_date_only.sql          # Phase 2 experiment: query A, date filter only
│   │   ├── 09_partition_test_with_partition.sql     # Phase 2 experiment: query B, plus year and month
│   │   └── 10_ to 13_report_*.sql                   # report: facts for one quarter
│   ├── scripts/
│   │   ├── config.py                # local paths and settings
│   │   ├── to_parquet.ipynb         # prototyping only (Phase 1): CSV → typed Parquet
│   │   ├── zip_to_parquet.py        # Phase 2: quarter ZIP → one Parquet file per day
│   │   ├── zip_to_parquet.ipynb     # prototyping only: notebook version of zip_to_parquet.py
│   │   ├── glue_convert_quarter.py  # Phase 2: Glue job entry script
│   │   ├── check_and_ingest.py      # Phase 2: Lambda that checks for and downloads new quarters
│   │   ├── gen_drivestats_ddl.py    # Phase 2: writes 07_create_drivestats.sql
│   │   ├── drive_report.py          # report: Athena facts, then Claude-written text
│   │   └── run_report.py            # report: command line, saves the report to S3
│   ├── app/
│   │   └── streamlit_app.py         # report: Streamlit app (run locally)
│   └── test/                        # pytest code/test -v
├── data/                            # local copies of the data
│   ├── csv/                         # sample daily CSV files
│   ├── manifest/drivestats/         # done-markers copied from S3
│   ├── parquet/                     # local Parquet output (year=*/ not committed)
│   ├── sample_reports/              # sample report and the facts it was written from
│   └── zip/                         # quarter ZIPs (not committed)
└── docs/
    ├── phase2_plan.md               # Phase 2 plan
    └── smart_attributes.csv         # SMART attribute names and meanings
```

## Python environment setup

The notebooks and scripts run in a virtual environment (`.venv/`): a project-local
copy of Python with its own packages, so this project's versions never clash with
other projects. Built with Python 3.12 on macOS.

1. **Create the environment** in the project folder:
   ```bash
   python3 -m venv .venv
   ```
2. **Activate it** (the prompt then starts with `(.venv)`):
   ```bash
   source .venv/bin/activate
   ```
3. **Install the pinned packages:**
   ```bash
   pip install -r requirements.txt
   ```
   In Jupyter or VS Code, select `.venv` as the notebook kernel.
4. **Set the bucket name:** copy `.env.example` to `.env` and set `DRIVE_BUCKET`.
   `.env` is never committed, so the bucket name and API keys stay out of Git.
   The report needs a few more settings, listed in
   [Run the report](#run-the-report).

### Day to day

| Task | Command |
| --- | --- |
| Activate in a terminal | `source .venv/bin/activate` |
| Install a new package | `%pip install <name>` in the notebook, or `pip install <name>` in an activated terminal |
| Update the package list | `pip freeze > requirements.txt` |
| Run the tests | `pytest code/test -v` |
| Make a report | `python code/scripts/run_report.py --quarter 2025Q1` |
| Start the report app | `streamlit run code/app/streamlit_app.py` |
| Leave the environment | `deactivate` |
| Start over if it breaks | Delete `.venv/` and repeat Steps 1–3, or use `pip install -r requirements.txt` |

## Data source

Hard drive data and statistics © Backblaze, from the
[Backblaze Drive Stats dataset](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data),
used under its terms: Backblaze is cited as the source and the data is not sold.
