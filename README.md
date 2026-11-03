# Drive Reliability Data Lake

A serverless data lake on AWS that turns Backblaze's public drive telemetry
(daily SMART snapshots of HDDs and SSDs, one row per drive per day) into queryable
tables, then measures how storage format affects query cost.

**Status:** Phase 1 prototype — manual ingest, CSV and Parquet tables in Athena.

## Why this project

Backblaze publishes daily health data for 300,000+ drives. This project builds the
pipeline a data team would use to answer questions such as *which drive models fail
most often?* — starting with the smallest version that works end to end, then adding
automation, security and infrastructure as code in later phases.

## Architecture (prototype)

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
| Storage | Amazon S3 | `raw/` keeps the original CSV unchanged; `curated/` holds typed Parquet |
| Catalog | AWS Glue Data Catalog | Table schemas pointing at S3 folders (schema-on-read) |
| Query | Amazon Athena | Serverless SQL, billed per byte scanned |
| Transform | Python (pandas, PyArrow) | CSV → Parquet with explicit column types |

## What I built

1. **Explored the data locally** — one row per drive per day; `failure = 1` marks a
   drive's last working day.
2. **Created an S3 bucket** with Block Public Access on, and uploaded
   `<N>` daily CSV files from `<quarter>` to `raw/`.
3. **Queried the raw CSV with Athena** — an external table over `raw/`, then failures
   per day and per drive model.
4. **Converted to Parquet** and created a second table over `curated/`.
5. **Verified both tables match** with an `EXCEPT` query that returns 0 rows when
   every CSV result also exists in Parquet.

## Results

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

## Lessons learned

- **Schema-on-read hides errors until query time.** A CSV table accepts any text;
  a bad value only shows up as NULL in results.
- **Parquet types must match across files.** One file wrote `failure` as a string
  (`BINARY`) instead of an integer, and Athena rejected the whole query with
  `HIVE_BAD_DATA`. Fix: cast columns explicitly before writing and check every
  file's schema with PyArrow.
- `<add your own>`

## Repository layout

```
drive_analysis/
├── README.md
├── requirements.txt                 # pinned Python packages (pip freeze)
├── .venv/                           # local virtual environment (not committed)
├── code/
│   ├── athena_sql/                  # run in Athena in this order
│   │   ├── 01_create_db_smart_logs.sql              # database db_smart_logs
│   │   ├── 02_create_ext_tbl_smart_log.sql          # CSV table over raw/
│   │   ├── 03_csv_sel_drv_fail.sql                  # failed drives, CSV table
│   │   ├── 04_create_ext_tbl_curated.sql            # Parquet table curated_temp
│   │   ├── 05_parq_sel_drv_fail.sql                 # same query, Parquet table
│   │   └── 06_compare_failure_cnt_csv_parquet.sql   # EXCEPT check, expects 0 rows
│   └── scripts/
│       └── to_parquet.ipynb         # CSV → typed Parquet
└── data/                            # local copies of the data (not committed)
    ├── csv/
    │   ├── 2013-12-30.csv
    │   ├── 2013-12-31.csv
    │   └── see_data.ipynb           # first look at the raw CSV
    └── parquet/
        └── 2013-12-30.parquet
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

### Day to day

| Task | Command |
| --- | --- |
| Activate in a terminal | `source .venv/bin/activate` |
| Install a new package | `%pip install <name>` in the notebook, or `pip install <name>` in an activated terminal |
| Update the package list | `pip freeze > requirements.txt` |
| Leave the environment | `deactivate` |
| Start over if it breaks | Delete `.venv/` and repeat Steps 1–3, or use `pip install -r requirements.txt` |

## How to reproduce

Prerequisites: an AWS account, the Python environment above, and the AWS CLI
(or AWS CloudShell).

1. Download a quarter from [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data)
   and keep a few daily CSV files in `data/csv/`.
2. Create an S3 bucket in `ap-southeast-2` and upload the CSV files to `raw/`.
3. In Athena, run `code/athena_sql/01` to `03` in order.
4. Run `code/scripts/to_parquet.ipynb` to write the Parquet files and upload them to S3.
5. Run `code/athena_sql/04` and `05`, then `06` — expect 0 rows.

Estimated cost for the prototype: under USD 0.30 (S3 storage plus a few dozen Athena queries).

## Roadmap

- [x] Phase 1 — working prototype (this README)
- [ ] Phase 2 — automate ingest with EventBridge + Lambda; Glue job; partition by date
- [ ] Phase 3 — full history, schema-change handling, least-privilege IAM, CloudWatch alerts
- [ ] Phase 4 — Terraform for every resource; dashboard of failure rates and SMART trends

## Data source

Hard drive data and statistics © Backblaze, from the
[Backblaze Drive Stats dataset](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data),
used under its terms: Backblaze is cited as the source and the data is not sold.
