# Drive Reliability Data Lake on AWS with AI Analysis by Claude

A serverless data lake on AWS that turns Backblaze's public drive telemetry
(daily SMART snapshots of HDDs and SSDs, one row per drive per day) into queryable
tables, and uses Claude, Anthropic's large language model (LLM), to explain the data in
plain English. Each quarter, Athena computes the reliability figures, and Claude writes a
reliability report that uses only those figures. A user can also ask their own question
about the drive data in plain English. From the question, Claude writes an Athena SQL
query, and after the query has passed three guardrails and Athena has run it, Claude
turns the result rows back into a plain-English answer that uses only numbers from those
rows. The project also measures how storage format and partitioning affect query cost
and speed.

<details>
<summary><b>Contents</b></summary>

- [Introduction and overview](#introduction-and-overview)
  - [How AI is used](#how-ai-is-used)
  - [Output: quarterly drive reliability report](#output-quarterly-drive-reliability-report)
  - [Output: answers to questions in plain English](#output-answers-to-questions-in-plain-english)
- [System architecture](#system-architecture)
  - [Ingest pipeline: from Backblaze to Athena](#ingest-pipeline-from-backblaze-to-athena)
  - [Quarterly reliability report](#quarterly-reliability-report)
  - [Questions in plain English: text-to-SQL and SQL-to-text](#questions-in-plain-english-text-to-sql-and-sql-to-text)
- [Data design](#data-design)
  - [S3 layout](#s3-layout)
  - [Athena table drivestats](#athena-table-drivestats)
  - [Done-marker](#done-marker)
  - [Query History record](#query-history-record)
- [Interface design](#interface-design)
  - [Ingest pipeline interfaces](#ingest-pipeline-interfaces)
  - [Report interfaces](#report-interfaces)
  - [Security Guardrails](#security-guardrails)
- [Component design](#component-design)
  - [Ingest and report modules](#ingest-and-report-modules)
  - [Repository layout](#repository-layout)
- [User interface design](#user-interface-design)
- [Assumptions and dependencies](#assumptions-and-dependencies)
  - [Python environment setup](#python-environment-setup)
  - [Run the report](#run-the-report)
  - [Ask a question](#ask-a-question)
- [Development phases (step by step execution)](#development-phases-step-by-step-execution)
  - [Phase 3: questions in plain English (in progress)](#phase-3-questions-in-plain-english-in-progress)
    - [Background and goals](#background-and-goals)
    - [Progress](#progress)
  - [Phase 2: automated ingest (ongoing)](#phase-2-automated-ingest-ongoing)
    - [Background and goals](#background-and-goals-1)
    - [Progress](#progress-1)
    - [Experiment: query performance with and without partitioning](#experiment-query-performance-with-and-without-partitioning)
  - [Phase 1: prototype (done)](#phase-1-prototype-done)
    - [Background and goals](#background-and-goals-2)
    - [What I built](#what-i-built)
    - [Results: CSV vs Parquet](#results-csv-vs-parquet)
    - [Lessons learned](#lessons-learned)
    - [How to reproduce Phase 1](#how-to-reproduce-phase-1)
  - [Roadmap](#roadmap)
- [Terminologies (Glossary)](#terminologies-glossary)
- [References](#references)
  - [Data source](#data-source)

</details>

## Introduction and overview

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
most often?*, and uses an LLM to turn the answers into plain-English reports and to
answer the user's own questions. It starts
with the smallest version that works end to end, then adds automation, security and
infrastructure as code in later phases.

### How AI is used

| Use | What the AI does | What keeps it reliable | Status |
| --- | --- | --- | --- |
| Quarterly report | From the figures that Athena computes, Claude writes a reliability report for the quarter. | The prompt allows only numbers from the figures, and the figures are saved next to the report so that every number can be checked. | Done |
| Questions in plain English | From a question that the user types, Claude writes an Athena SQL query, and after Athena runs it, Claude answers from the result rows. | The SQL must pass three guards before it runs: a SQL validator, a 1 GB scan cap per query and an IAM role that can only read the drive data. | Phase 3, in progress |

### Output: quarterly drive reliability report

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

The recording below shows the Quarterly report page generating the 2025Q2 report. The
wait while Athena runs the queries and Claude writes the report is shortened, and the
scroll through the report plays at 1.5× speed. The Query Cost table at the end shows that this run cost
$0.001704: four Athena queries and one LLM call of 2,701 input and 2,457 output tokens.

![The Quarterly report page generates the 2025Q2 report, shows four headline tiles and the report, then opens Facts behind this report and the Query Cost table with a total of $0.001704](docs/reliability_report_generation_small.gif)

**Where it came from.** Every number in the report was computed by Athena, and a
Claude model wrote the text around those numbers.

1. The ingest pipeline loaded Backblaze's Q1 2025 data into S3 as partitioned Parquet.
   In this pipeline, EventBridge Scheduler triggers the Lambda `check_and_ingest` every
   Monday. The Lambda downloads the new quarter's ZIP from Backblaze into S3 and starts
   the Glue job that converts it to one Parquet file per day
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

### Output: Ask a question (plain text to SQL query functionality)

On the Ask a question page of the Streamlit app, the user types a question about the
drive data, such as "Which models had the highest AFR in 2024?", and gets an answer
without writing SQL. From the question, Claude writes an Athena SQL query (text-to-SQL).
After three guardrails have checked the query and Athena has run it, Claude writes the
answer from the result rows only (SQL-to-text). The page shows the answer first, followed
by the result table, the SQL query and the cost of each step.

In the recording below, the user asks "How many drives failed each month in 2025Q1?". The
wait is shortened, and the rest plays at 1.5× speed. Claude answers:

> In the first quarter of 2025, 377 drives failed in month 1 (January), 322 in month 2
> (February), and 368 in month 3 (March).

The three months add up to 1,067 failures, the same total as the Q1 2025 report above.
The SQL query tab shows the query that Claude wrote, with the `year` filter and the
`LIMIT 50` that the G1 SQL Validator requires. The Query Cost table shows that the
question cost $0.000991: two LLM calls and one Athena query that scanned 13,551 bytes,
billed as 10 MB.

![The Ask a question page answers "How many drives failed each month in 2025Q1?" with 377, 322 and 368 failures for January to March, then shows the result table, the SQL query and the Query Cost table with a total of $0.000991](docs/sql_to_text.gif)

How it works and how to run it are in
[Questions in plain English](#questions-in-plain-english-text-to-sql-and-sql-to-text).

## System architecture

The system has three parts. The ingest pipeline loads each new quarter of Backblaze data into Athena. The quarterly reliability report turns that data into a written report. The question page answers a user's own questions about the same data.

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

Loaded so far: Q1 2025 (90 days, about 309,000 drives a day) and Q2 2025 (91 days, about
317,000 drives a day).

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
| `code/app/pages/report.py` | This page of the local Streamlit app lets the user pick a loaded quarter, shows its saved report with the facts and the cost behind it, and generates a new report. |
| `docs/smart_attributes.csv` | This file supplies the plain-language meaning of each SMART attribute, which is sent to the model as a glossary. |

The model's rules are in `SYSTEM_RULES` in `drive_report.py`. The most important rule
is that the report may only use numbers that appear in the facts. The facts are saved
next to every report, so any number can be checked.

**Model provider.** `LLM_PROVIDER` in `.env` chooses where the model runs. With
`anthropic` the report uses the Claude API, and with `bedrock` it uses Amazon Bedrock.
The sample report was made with the Claude API, because the Bedrock quota for this new
AWS account was still 0. Switching back to Bedrock needs no code change.

**Generating a report in the app.** On the Quarterly report page of the Streamlit app,
the user picks a loaded quarter from the Quarter list, which shows the newest quarter
first. When no report is saved for that quarter yet, the page shows a **Generate report**
button. When a report is already saved, the button reads **Regenerate report**, and it
writes a new report from the latest data that replaces the saved one. Either button runs
the same `make_report` and `save_report` functions as `run_report.py`, so the app and the
command line produce the same files. Opening a saved report only reads it from S3, so it
costs nothing.

The report records what it cost to make. Next to the report and its facts, `make_report`
saves `reports/drivestats/<quarter>_cost.json`, which holds the bytes scanned and the cost
of each of the four Athena queries, and the input and output tokens and the cost of the
LLM call. Each quarter therefore has three files in `reports/drivestats/`: the report
(`<quarter>.md`), the facts it was written from (`<quarter>_facts.json`) and the cost of
the run (`<quarter>_cost.json`). The folder currently holds the reports for 2025Q1 and
2025Q2. The 2025Q1 report and its facts are copied into `data/sample_reports/`, while the
2025Q2 report is kept only in S3. Generating a report again for the same quarter
overwrites its three files, so the folder never holds two reports for one quarter.

### Questions in plain English: text-to-SQL and SQL-to-text

The question page lets a user ask about the drive data in plain language. Claude writes
the SQL query and later the answer, but it never runs anything itself. Python code checks
every query before Athena receives it, and Athena runs each query under a role that can
only read the drive data.

```mermaid
flowchart LR
    Q["Question Input<br/>(Streamlit page)"] --> W["SQL Writer<br/>text to SQL"]
    K["Schema Context<br/>columns, definitions,<br/>SQL 10–13 examples"] --> W
    W --> G{"Security Guardrails<br/>G1 SQL Validator"}
    G -- "rejected" --> V
    G -- "passes" --> R["Query Runner<br/>Athena workgroup<br/>G2 Scan Cap · G3 Access Policy"]
    R <--> S[("S3 curated Parquet<br/>db_smart_logs.drivestats")]
    R --> A["Answer Writer<br/>SQL to text"]
    A --> V["Results View<br/>answer, SQL, table,<br/>bytes scanned and cost"]
    V -.-> H[("Query History<br/>S3 asks/drivestats/")]
```

| Component | Role |
| --- | --- |
| Question Input | The Ask a question page (`code/app/pages/ask.py`) collects the user's question and passes it to the SQL Writer. |
| Schema Context | `build_schema_context` builds the description of the `drivestats` table from its DDL, the SMART glossary and the report queries 10 to 13, so the LLM always sees the actual table and the project's definitions. |
| SQL Writer | `generate_sql_from_question` sends the question and the Schema Context to Claude and receives one Athena SQL query, plus a note of any assumption. When the data cannot answer the question, it returns the reason instead of a query. |
| Security Guardrails | Three independent layers, G1 to G3, stop queries that could change data, read other tables or scan too much. They are described under [Security Guardrails](#security-guardrails). |
| Query Runner | `AthenaQueryRunner` runs the validated query in the `drivestats_query_workgroup` Athena workgroup and returns the result rows, the bytes scanned and the cost. |
| Answer Writer | `generate_answer_from_rows` sends the question, the SQL query and the result rows to Claude and receives a plain-language answer that uses only numbers from the rows. |
| Results View | The Ask a question page shows the answer or the reason, the result table, the SQL query and a Query Cost section with the cost of each step. |
| Query History | `S3QueryHistoryStore` saves a record of every run to S3 under `asks/drivestats/`, so costs can be tracked and past questions can be reused for evaluation. |

Each run ends with one of six statuses. The status is `ok` when Athena ran the query and
Claude answered. It is `no_sql` when the data cannot answer the question, `rejected` when
the G1 SQL Validator rejected the query, `stopped` when the G2 Scan Cap stopped it, and
`failed` when Athena failed it for another reason. It is `no_data` when the query scanned
0 bytes, because the months it asked for are not loaded. Every status, including the ones
where no query ran, produces a Results View and a Query History record.

The pipeline logic in `ask_drivestats.py` is a set of plain functions that receive the
Athena, LLM and S3 adapters as arguments. Only `ask_factory.py` reads the settings and
builds the adapters, so the tests can pass in fakes and never call AWS or the LLM. The
full design is in [docs/phase3_plan_adapter.md](docs/phase3_plan_adapter.md).

## Data design

### S3 layout

All data lives in one S3 bucket, whose name is set by `DRIVE_BUCKET` in `.env` and is
never written in code. Each folder has one job.

| Folder | What it holds |
| --- | --- |
| `raw/drivestats/` | This folder holds each quarter's ZIP exactly as Backblaze publishes it, for example `data_Q1_2025.zip`, so a quarter can be converted again without downloading it again. |
| `curated/drivestats/` | This folder holds one Parquet file per day under `year=YYYY/month=MM/`, for example `year=2025/month=01/2025-01-01.parquet`. The Athena table `drivestats` reads it. |
| `_manifests/drivestats/` | This folder holds one done-marker per finished quarter, for example `2025Q1.json`. |
| `reports/drivestats/` | This folder holds each quarter's report, facts and cost record, described under [Quarterly reliability report](#quarterly-reliability-report). |
| `asks/drivestats/` | This folder holds one Query History record per question, described under [Query History record](#query-history-record). |

### Athena table `drivestats`

The table `db_smart_logs.drivestats` has one row per drive per day. Its DDL,
`code/athena_sql/07_create_drivestats.sql`, is generated by `gen_drivestats_ddl.py` from
`docs/smart_attributes.csv`, so every SMART column carries a comment that says what it
measures.

| Column | Type | What it holds |
| --- | --- | --- |
| `date` | DATE | This column holds the day of the snapshot. |
| `serial_number`, `model` | STRING | These columns identify the drive and its model. |
| `capacity_bytes` | BIGINT | This column holds the drive's capacity in bytes. |
| `failure` | INT | This column is 1 on the drive's last working day before it failed, and 0 on every other day. |
| `smart_<id>_raw`, `smart_<id>_normalized` | DOUBLE | These columns hold the raw value and the vendor's normalized score of each SMART attribute. A missing value is NULL. |
| `year`, `month` | INT | These are the partition columns, taken from the S3 folder names. |

`zip_to_parquet.py` casts every column to a fixed type before it writes a file, so every
day has the same schema. In Phase 1, pandas guessed the type of `failure` per file, and
Athena rejected the whole query with `HIVE_BAD_DATA` when one file stored it as text.
The table uses partition projection: Athena works out the partition folders from the
`year` and `month` ranges in the table properties, so a new month needs no
`MSCK REPAIR TABLE` or Glue crawler before it can be queried.

### Done-marker

The Glue job writes a done-marker to `_manifests/drivestats/<quarter>.json` after every day
of the quarter has been converted. The marker maps each day to its row count, for example
`{"2025-01-01": 304957, "2025-01-02": 304842, ...}`. The Lambda reads the newest marker to
work out which quarter to fetch next, and the Streamlit app lists only quarters that have
a marker.

### Query History record

The Query History saves one JSON file per question under `asks/drivestats/`. The answer
and the result rows are not stored, because the saved SQL query reproduces them.

| Field | What it holds |
| --- | --- |
| `asked_at_utc` | This field holds the UTC time of the run, which is used to add up the cost by month. |
| `user_question` | This field holds the question exactly as the user typed it. |
| `sql_query` | This field holds the SQL query that the SQL Writer returned. |
| `status` | This field holds one of the six statuses, such as `ok` or `rejected`. |
| `failure_reason` | This field holds the explanation when the status is not `ok`, and is empty otherwise. |
| `bytes_scanned`, `cost_usd` | These fields hold the bytes that Athena scanned and the cost of the Athena query at the price set when it ran. |
| `llm_model_id`, `llm_provider` | These fields hold the model that wrote the SQL and whether it ran on Bedrock or the Claude API, so models can be compared during evaluation. |
| `sql_writer_input_tokens`, `sql_writer_output_tokens`, `sql_writer_cost_usd` | These fields hold the tokens that the SQL Writer's LLM call used and its cost at the LLM prices set when it ran. |
| `answer_writer_input_tokens`, `answer_writer_output_tokens`, `answer_writer_cost_usd` | These fields hold the same values for the Answer Writer, and are empty when the Answer Writer did not run. |
| `total_cost_usd` | This field holds the cost of every step that ran, added up. It is empty when an LLM price is not set. |

Each LLM call's cost is worked out from the token counts that Bedrock and the Claude API
return with every reply: the input tokens times `LLM_INPUT_PRICE_PER_MTOK`, plus the
output tokens times `LLM_OUTPUT_PRICE_PER_MTOK`, divided by one million. An LLM call has
no minimum charge, while Athena bills at least 10 MB per query.

## Interface design

### Ingest pipeline interfaces

The ingest pipeline's parts pass work to each other through a few small, fixed inputs.
The bucket name always arrives as a setting, never as a value in the code.

| Interface | What passes through it |
| --- | --- |
| Backblaze download | The Lambda downloads `https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q<n>_<year>.zip`, for example `data_Q1_2025.zip`. An HTTP 404 response means the quarter is not published yet, and the Lambda returns `{"quarter": "2025Q3", "status": "not published yet"}`. |
| Lambda event | EventBridge Scheduler sends an empty event `{}`, and the Lambda works out the next quarter from the done-markers. A manual run can send `{"quarter": "2017Q1"}` to fetch one quarter. After a download, the Lambda returns `{"quarter": ..., "status": "ingested", "glue_run": <run ID>}`. |
| Lambda environment variables | `DRIVE_BUCKET` names the bucket, `GLUE_JOB` names the Glue job to start, and `START_AFTER` names the quarter before the first one to load, which is used only when no done-marker exists yet. |
| Glue job parameters | The Lambda starts the Glue job with `--bucket` and `--quarter`. A test run can add `--max_files` to convert only the first few days. |

### Report interfaces

`make_report(athena, llm, quarter, sql_dir, smart_csv, model_id, workgroup, ...)` in
`drive_report.py` receives the Athena and LLM clients, the model ID and the workgroup as
arguments, and returns the report, its facts and its cost. `save_report` and
`load_report` write and read the three report files in `reports/drivestats/`. Because the
module reads no settings itself, `run_report.py` and the Quarterly report page call the
same functions, and the tests pass in dummy clients. On the command line,
`run_report.py --quarter 2025Q1` makes and saves one quarter's report, and `--no-save`
only prints it.

### Security Guardrails

The SQL query comes from an LLM working from a user's question, so neither the question
nor the query is trusted. Each guardrail is enforced in a different place, so a failure in
one does not remove the others.

| Guardrail | What it enforces | Where |
| --- | --- | --- |
| G1 SQL Validator | The validator runs before Athena receives the query. The query must be a single `SELECT` or `WITH` statement, read only `db_smart_logs.drivestats` and filter on `year`. The validator rejects `SELECT *` and adds a `LIMIT` when one is missing. It parses the SQL with sqlglot, because text pattern checks can be bypassed with comments or nested queries. | `validate_sql_query` in `ask_drivestats.py` |
| G2 Scan Cap | The Athena workgroup stops any query that scans more than 1 GB. The workgroup overrides client-side settings, so the app cannot raise or remove the cap. | Athena workgroup `drivestats_query_workgroup` |
| G3 Access Policy | The app's IAM role can only run queries in that workgroup, read the `drivestats` table and its files, write Athena results and write Query History records. It cannot change data or read other tables, even if a query gets past G1. | IAM role `drivestats_query_role` |

## Component design

### Ingest and report modules

Each module keeps its main logic apart from where it runs, so the same function runs on a
laptop, in Glue, in a Lambda and in the tests.

| Module | What it does |
| --- | --- |
| `zip_to_parquet.py` | This module reads each daily CSV straight from the quarter ZIP, casts every column to its fixed type in `fix_dtypes`, and writes one Parquet file per day to a local folder or to S3. It runs both on a laptop and inside the Glue job, so it works on Python 3.12 and on Glue's Python 3.9 with pandas 1.4.2. |
| `glue_convert_quarter.py` | This Glue entry script reads the job parameters, calls `zip_to_parquet` on the quarter's ZIP in S3 and writes the done-marker last. `zip_to_parquet.py` must be uploaded to S3 and listed in the job's `--extra-py-files`, so Glue can import it. |
| `check_and_ingest.py` | This Lambda works out the next quarter with `last_done` and `next_quarter`, streams the ZIP from Backblaze to S3 and starts the Glue job without waiting for it. |
| `gen_drivestats_ddl.py` | This script writes `07_create_drivestats.sql` from `docs/smart_attributes.csv`, so the table's column comments always match the SMART glossary. |
| `drive_report.py` | This module runs the report queries, builds the prompt, calls the model and saves or loads the report files. It has no UI code and does not import `config`. |

### Repository layout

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
│   │   ├── run_report.py            # report: command line, saves the report to S3
│   │   ├── ask_drivestats.py        # Phase 3: SQL Writer, G1 SQL Validator, Answer Writer
│   │   ├── ask_types.py             # Phase 3: statuses, result types and LLM reply type
│   │   ├── adapters.py              # Phase 3: Athena, LLM and Query History adapters
│   │   ├── ask_factory.py           # Phase 3: reads the settings and builds the adapters
│   │   ├── run_sql_writer.py        # Phase 3: sample questions to SQL only, nothing runs in Athena
│   │   └── run_ask.py               # Phase 3: questions end to end from the command line
│   ├── app/
│   │   ├── streamlit_app.py         # Streamlit app entry point: page menu and sidebar
│   │   ├── common.py                # sidebar, glossary and cost table shared by both pages
│   │   └── pages/
│   │       ├── report.py            # Quarterly report page
│   │       └── ask.py               # Phase 3: Ask a question page
│   ├── test/                        # pytest code/test -v
│   └── tests/                       # Phase 3 tests: pytest code/tests -v
├── data/                            # local copies of the data
│   ├── csv/                         # sample daily CSV files
│   ├── manifest/drivestats/         # done-markers copied from S3
│   ├── parquet/                     # local Parquet output (year=*/ not committed)
│   ├── sample_reports/              # sample report and the facts it was written from
│   └── zip/                         # quarter ZIPs (not committed)
└── docs/
    ├── phase2_plan.md               # Phase 2 plan
    ├── phase3_plan_adapter.md       # Phase 3 plan (copy of the Claude Doc)
    └── smart_attributes.csv         # SMART attribute names and meanings
```

## User interface design

The Streamlit app is called Drive Reliability Explorer and runs locally. It has two
pages, Quarterly report and Ask a question, which the user picks in the sidebar menu. The
sidebar is shared by both pages. It shows the loaded quarters, how the open page's content
is generated, key terms and the SMART attributes, with a searchable list of every
attribute.

```text
+ Sidebar ----------------+  + Ask a question --------------------------------+
| Drive Reliability       |  | Instruction line                               |
| Explorer                |  | Try an example:  (pill)  (pill)  (pill)        |
|  Quarterly report       |  | +- Question ---------------------------------+ |
|  Ask a question         |  | |                                            | |
| Data loaded: 2025Q1     |  | +--------------------------------------------+ |
| v How answers are       |  | [ Ask ]                                        |
|   generated (steps)     |  | +- [Answered] badge -------------------------+ |
| Key terms               |  | | Answer text                                | |
| > SMART attributes      |  | +--------------------------------------------+ |
+-------------------------+  | [ Result table ]  [ SQL query ]   (tabs)       |
                             | > Query Cost                                   |
                             +------------------------------------------------+
```

The Quarterly report page, which came before the question page, uses the same sidebar:

```text
+ Quarterly Drive Reliability Report ----------------------------------+
| Instruction line                                                     |
| Quarter: [ 2025Q2 · Apr–Jun 2025  v ]      [ Regenerate report ]     |
| [ Drive-days ] [ Average drives per day ] [ Failures ] [ AFR ]       |
| +- Report ---------------------------------------------------------+ |
| | Report text written by Claude                                    | |
| +------------------------------------------------------------------+ |
| > Facts behind this report                                           |
| > Query Cost                                                         |
| Want to know something the report does not cover?                    |
| [ Ask your own question ]                                            |
+----------------------------------------------------------------------+
```

1. On Ask a question, the user clicks an example question or types one, and selects Ask.
2. The page shows a coloured status badge with the answer or the reason. For an answer,
   the Result table and SQL query tabs follow.
3. The Query Cost section at the bottom lists each step's bytes scanned or tokens, its
   cost and the total.
4. On Quarterly report, the user picks a quarter to read its saved report under four
   headline tiles, followed by Facts behind this report and Query Cost. Regenerate report
   writes a new one, and Ask your own question opens the question page.

Every badge and section has a text label besides its colour and icon, so no meaning
depends on colour alone.

## Assumptions and dependencies

### Python environment setup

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

#### Day to day

| Task | Command |
| --- | --- |
| Activate in a terminal | `source .venv/bin/activate` |
| Install a new package | `%pip install <name>` in the notebook, or `pip install <name>` in an activated terminal |
| Update the package list | `pip freeze > requirements.txt` |
| Run the tests | `pytest code/test code/tests -v` |
| Make a report | `python code/scripts/run_report.py --quarter 2025Q1` |
| Ask a question from the command line | `python code/scripts/run_ask.py --question "<question>"` |
| Start the app | `streamlit run code/app/streamlit_app.py` |
| Leave the environment | `deactivate` |
| Start over if it breaks | Delete `.venv/` and repeat Steps 1–3, or use `pip install -r requirements.txt` |

### Run the report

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

### Ask a question

The question page needs AWS resources that Phase 3 build step 3 created: the Athena
workgroup `drivestats_query_workgroup` with its 1 GB scan cap, and the IAM role
`drivestats_query_role` with its policy. The AWS profile `drivestats-query` in
`~/.aws/config` lets local code act as that role. The profile lives outside the
repository, so the account ID in it is never committed.

1. Besides the report settings, set these in `.env` (see `.env.example`):
   ```
   ASK_AWS_PROFILE=drivestats-query
   ASK_WORKGROUP=drivestats_query_workgroup
   ATHENA_PRICE_PER_TB=5.00
   LLM_INPUT_PRICE_PER_MTOK=0.10
   LLM_OUTPUT_PRICE_PER_MTOK=0.50
   ```
   The question page refuses to start when `ASK_AWS_PROFILE` is empty, so SQL written by
   the LLM never runs without the G3 Access Policy. When a price is empty, the tokens and
   bytes are still recorded, but the cost shows as "price not set".
2. From the project root, with `.venv` active, run one of these:
   ```bash
   python code/scripts/run_ask.py                                      # three check questions
   python code/scripts/run_ask.py --question "How many drives failed in March 2025?"
   streamlit run code/app/streamlit_app.py                             # Ask a question page
   ```

Each question makes two LLM calls and one Athena query. The costs shown are estimates
from the prices set in `.env`, not from AWS or Anthropic billing data.

## Development phases (step by step execution)

The project is built in phases. Each phase starts from what the previous phase delivered and ends with a review.

### Phase 3: questions in plain English (in progress)

#### Background and goals

The quarterly report answers four fixed questions. Phase 3 lets a user ask their own
questions about the drive data in plain language, without writing SQL. Claude writes the
SQL query from the question, and after Athena runs it, Claude writes the answer from the
result rows. Because the query comes from an LLM working from a user's question, it must
pass three guardrails before it runs, and every run records its cost.

Exit gate: 15 to 20 test questions with known correct answers run once each, and every
answer, query, bytes scanned and cost is recorded. The full plan is in
[docs/phase3_plan_adapter.md](docs/phase3_plan_adapter.md).

#### Progress

| Step | Status | Code |
| --- | --- | --- |
| 1 Types, Schema Context, LLM clients and SQL Writer | Done | `code/scripts/ask_types.py`, `code/scripts/ask_drivestats.py`, `code/scripts/adapters.py`, `code/scripts/run_sql_writer.py` |
| 2 G1 SQL Validator | Done | `validate_sql_query` in `ask_drivestats.py`, `code/tests/test_validate_sql_query.py` |
| 3 G2 Scan Cap and G3 Access Policy | Done | Athena workgroup and IAM role, checked by `code/tests/test_aws_setup.py` |
| 4 Query Runner and Answer Writer | Done | `AthenaQueryRunner` in `adapters.py`, `answer_user_question` in `ask_drivestats.py`, `code/scripts/run_ask.py` |
| 5 Wiring, Question Input, Results View and Query History | Built, in review | `code/scripts/ask_factory.py`, `S3QueryHistoryStore` in `adapters.py`, `code/app/pages/ask.py` |
| 6 Evaluation and documentation | To do | 15 to 20 test questions with known answers |

**Next:** the review of build step 5, then the evaluation run of build step 6.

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

### Roadmap

- [x] Phase 1: working prototype
- [x] Phase 2: automated ingest with EventBridge Scheduler, Lambda and a Glue job, with data partitioned by date
- [x] Quarterly reliability report written by Claude from Athena facts, with a command-line script and a Streamlit app
- [ ] Phase 3: questions in plain English. Claude turns a question into SQL, Athena runs it, and Claude answers from the result (in progress)
- [ ] Phase 4 (tentative, still being planned): full history, schema-change handling, least-privilege IAM, CloudWatch alerts
- [ ] Phase 5 (tentative, still being planned): Terraform for every resource, and a dashboard of failure rates and SMART trends

## Terminologies (Glossary)

| Term | Meaning |
| --- | --- |
| Done-marker | A done-marker is the JSON file that the Glue job writes to `_manifests/drivestats/` after it has converted every day of a quarter. |
| Partition projection | Partition projection is an Athena table setting that works out the partition folders from value ranges in the table properties, so new months need no catalog update. |
| Text-to-SQL | Text-to-SQL is the step in which the LLM turns a question in plain language into an SQL query. |
| SQL-to-text | SQL-to-text is the step in which the LLM turns the rows that a query returned into an answer in plain language. |
| Schema Context | The Schema Context is the description of the table, its definitions and its example queries that the SQL Writer sends to the LLM. |
| G1 SQL Validator | The G1 SQL Validator is the check in Python that rejects any query that is not read-only, reads another table or lacks a `year` filter, and adds a LIMIT when one is missing. |
| G2 Scan Cap | The G2 Scan Cap is the Athena workgroup setting that stops any query after it scans 1 GB. |
| G3 Access Policy | The G3 Access Policy is the IAM role policy that lets the question page's queries only read the drive data and write their results. |
| Athena workgroup | An Athena workgroup is a named group of Athena settings that holds the scan cap and the results location for its queries. |
| Token | A token is the unit an LLM reads and writes, about three quarters of an English word. LLM calls are billed per token. |
| Query History | The Query History is the set of JSON records in S3 of every question asked, with its query, status, tokens and costs. |
| Adapter | An adapter is a class that wraps one external service, such as Athena or the LLM, so the service can be swapped or replaced by a fake in tests. |

## References

- [Phase 3 plan](https://claude.ai/artifact/7GGJy7Zk8wvb2rD3xce4to) is the Claude Doc that
  describes the question page in full. A copy is in
  [docs/phase3_plan_adapter.md](docs/phase3_plan_adapter.md).
- [Amazon Athena pricing](https://aws.amazon.com/athena/pricing/) is the source of
  `ATHENA_PRICE_PER_TB`.
- [Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) is the source of the
  LLM prices when `LLM_PROVIDER` is `bedrock`.

### Data source

Hard drive data and statistics © Backblaze, from the
[Backblaze Drive Stats dataset](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data),
used under its terms: Backblaze is cited as the source and the data is not sold.
