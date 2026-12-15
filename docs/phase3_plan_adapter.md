# Phase 3 plan v2: text-to-SQL and SQL-to-text over Athena (adapter design)

> Copied from the Claude Doc https://claude.ai/artifact/7GGJy7Zk8wvb2rD3xce4to on 2026-12-15 (doc revision 60). The doc is the source of truth.

Dec 14, 2026 · @Angel

This design uses one adapter class for each external service (Athena, the LLM and S3), and it keeps the pipeline steps as plain functions that receive the adapters as arguments.

- [What it does](#what-it-does)
- [Components](#components)
  - [Security Guardrails](#security-guardrails)
  - [AWS resources](#aws-resources)
  - [Query History record](#query-history-record)
- [-Modules](#-modules)
- [Design](#design)
  - [Steps](#steps)
  - [Call sequence](#call-sequence)
  - [Class diagram](#class-diagram)
- [Types, enumerations and constants](#types-enumerations-and-constants)
  - [Data structures (ask\_types.py)](#data-structures-ask_typespy)
  - [Enumerations (ask\_types.py)](#enumerations-ask_typespy)
  - [Constants](#constants)
  - [Settings (config.py, .env.example)](#settings-configpy-envexample)
- [Reference](#reference)
  - [Adapter classes (adapters.py)](#adapter-classes-adapterspy)
  - [Pipeline functions (ask\_drivestats.py)](#pipeline-functions-ask_drivestatspy)
  - [Wiring (ask\_factory.py)](#wiring-ask_factorypy)
  - [Reused functions from drive\_report.py](#reused-functions-from-drive_reportpy)
  - [AWS and LLM service calls](#aws-and-llm-service-calls)
- [Decisions](#decisions)
- [Build steps](#build-steps)
- [Test plan](#test-plan)
- [Risks](#risks)

## What it does

This feature lets a user ask a question about the drive data in plain language and get an answer without writing SQL. For example, the user can type "Which models had the highest AFR in 2024?" in a browser. The app turns the question into an Athena SQL query, checks that the query is safe to run, runs it on the drive data in S3, and explains the result in plain language.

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

## Components

A question passes through the components in the order of the rows below. The call sequence is under Design.

| Component | What it does | Where it lives |
| --- | --- | --- |
| Question Input | Collects the user's question on a Streamlit page and passes it to the SQL Writer. | `code/app/pages/ask.py` |
| Schema Context | Builds the description of the `drivestats` table from its DDL and the SMART glossary, so it always matches the actual table. | `build_schema_context` in `code/scripts/ask_drivestats.py` |
| SQL Writer | Sends the question and the Schema Context to the LLM and receives one Athena SQL query on `db_smart_logs.drivestats`, plus a note of any assumption. | `generate_sql_from_question` in `ask_drivestats.py`, using an LLM client |
| Security Guardrails | Stops queries that could change data, read other tables or scan too much, using three independent layers (G1 to G3, below). | `validate_sql_query` in `ask_drivestats.py`, the Athena workgroup and the IAM policy |
| Query Runner | Runs the validated query in the `drivestats_query_workgroup` Athena workgroup and returns the result rows, bytes scanned and cost. | `AthenaQueryRunner.run_query` in `code/scripts/adapters.py`, wrapping `run_athena` from `drive_report.py` |
| Answer Writer | Sends the question, the SQL query and the result rows to the LLM and receives a plain-language answer that uses only numbers from the rows, plus a one-sentence explanation of the query. | `generate_answer_from_rows` in `ask_drivestats.py`, using an LLM client |
| Results View | Shows the answer first, then the SQL query in an expandable section, the full result table, and the bytes scanned with the cost. When G1 rejects a query, it shows the reason instead. | `code/app/pages/ask.py` |
| Query History | Saves a record of each run to S3 (fields below), so costs can be tracked and past questions reused for evaluation. | `S3QueryHistoryStore.save_query_record` in `adapters.py`, writing to `asks/drivestats/` |

### Security Guardrails

The SQL query comes from an LLM working from a user's question, so neither is trusted. Each layer is enforced in a different place, so a failure in one does not remove the others.

| Layer | What it enforces | Where |
| --- | --- | --- |
| G1 SQL Validator | Runs before Athena receives the query. The query must be a single `SELECT` or `WITH` statement, read only `drivestats` and filter on `year`. Rejects `SELECT *` and adds a `LIMIT` when missing. Parses with sqlglot (Trino dialect), because text pattern checks can be bypassed with comments or nested queries. | `validate_sql_query` |
| G2 Scan Cap | Stops any query that scans more than 1 GB. The `drivestats_query_workgroup` workgroup has "override client-side settings" on, so the app cannot raise or remove the cap. When the cap stops a query, Athena marks it `CANCELLED` with the reason `Bytes scanned limit was exceeded`. | Athena workgroup |
| G3 Access Policy | The app's role, `drivestats_query_role`, can only start queries in `drivestats_query_workgroup`, read the Glue catalog entry for `db_smart_logs.drivestats`, read files under `curated/drivestats/`, write Athena results under `athena_results/drivestats_query/` and write Query History records under `asks/drivestats/`. It therefore cannot change data or read other tables, even if a query gets past G1. | IAM policy `drivestats_query_policy` |

### AWS resources

Build step 3 created these resources. Your own IAM user created them, and the app uses only the role.

| Resource | Name | What it does |
| --- | --- | --- |
| Athena workgroup | `drivestats_query_workgroup` | Runs every query from the question page. It uses Athena engine version 3, enforces its own settings, stops any query that scans more than 1 GB (1,073,741,824 bytes) and writes results to `s3://$DRIVE_BUCKET/athena_results/drivestats_query/`. |
| IAM role | `drivestats_query_role` | Is the identity the app runs as. Only the account's own users can take on this role. |
| IAM policy | `drivestats_query_policy` | Lists everything the role may do, in the statements below. Anything not listed is denied. |
| AWS profile | `drivestats-query` in `~/.aws/config` | Lets local code and the AWS CLI act as the role. It signs in with the `default` profile and then takes on `drivestats_query_role`. The file is outside the repo, so the account ID in it is never committed. |

| Policy statement | Actions | Resource |
| --- | --- | --- |
| `AthenaWorkgroup` | `StartQueryExecution`, `GetQueryExecution`, `GetQueryResults`, `StopQueryExecution` and `GetWorkGroup` | The `drivestats_query_workgroup` workgroup only. |
| `GlueReadDrivestats` | `GetDatabase`, `GetTable`, `GetPartition` and `GetPartitions` | The Glue catalog, the `db_smart_logs` database and the `drivestats` table. |
| `ReadCuratedData` | `s3:GetObject` | Files under `curated/drivestats/`. |
| `WriteAthenaResults` | `s3:GetObject`, `s3:PutObject`, `s3:AbortMultipartUpload` and `s3:ListMultipartUploadParts` | Files under `athena_results/drivestats_query/`. |
| `BucketLocation` | `s3:GetBucketLocation` | The bucket itself, with no prefix condition. Athena calls it to verify the result bucket before every query, and a prefix condition makes that check fail with `INSUFFICIENT_PERMISSIONS`. |
| `ListAllowedPrefixes` | `s3:ListBucket` | The bucket, limited to the prefixes `curated/drivestats/*` and `athena_results/drivestats_query/*`. |
| `WriteQueryHistory` | `s3:PutObject` | Files under `asks/drivestats/`. |

`code/tests/test_aws_setup.py` checks these resources against real AWS. It is skipped unless `RUN_AWS_TESTS=1` is set, and one run costs about $0.0002.

### Query History record

One JSON file per run under `asks/drivestats/`. The answer and result rows are not stored, because the saved SQL query reproduces them.

| Field | What it holds |
| --- | --- |
| `asked_at_utc` | UTC time of the run, used to add up cost by month. |
| `user_question` | The question exactly as typed. |
| `sql_query` | The SQL query that the SQL Writer returned. |
| `status` | An `AskStatus` value: `ok`, `no_sql` (data cannot answer the question), `rejected` (by G1), `stopped` (by G2) or `failed` (Athena failed the query for another reason). Rejected questions are kept as evaluation test cases. |
| `failure_reason` | The explanation when `status` is not `ok`; None otherwise. |
| `bytes_scanned` | Bytes Athena scanned. |
| `cost_usd` | Cost at the Athena price set when the query ran, so it does not change if the price setting changes later. |
| `llm_model_id` | ID of the LLM that wrote the SQL, to compare models during evaluation. |
| `llm_provider` | An `LlmProvider` value: `bedrock` or `anthropic`. |

## -Modules

Each file holds one layer. Only `ask_factory.py` reads `config`, and only `adapters.py` and the reused functions talk to AWS or the LLM.

| Module | Holds | Imports `config` | Why it belongs there |
| --- | --- | --- | --- |
| `code/app/pages/ask.py` | Question Input, Results View | No | The only file with UI code. It gets its dependencies from `build_ask_dependencies` and calls `answer_user_question` and `save_query_record`. |
| `code/scripts/ask_factory.py` | `build_ask_dependencies` | Yes | The one place that creates boto3 clients and adapters from settings. A later Lambda handler calls the same function. |
| `code/scripts/ask_types.py` | `AthenaQueryResult`, `AthenaQueryStoppedError`, `AskStatus`, `LlmProvider` | No | Shared types. Both `adapters.py` and `ask_drivestats.py` import them, so neither has to import the other. |
| `code/scripts/adapters.py` | `AthenaQueryRunner`, `BedrockLlmClient`, `AnthropicLlmClient`, `S3QueryHistoryStore` | No | One class per external service, so a provider can be swapped and tests can pass fake adapters. |
| `code/scripts/ask_drivestats.py` | `build_schema_context`, `answer_user_question`, `generate_sql_from_question`, `validate_sql_query`, `generate_answer_from_rows`, `extract_tagged_text` | No | The pipeline only. No UI, no boto3 and no `config`, so it can move to Lambda unchanged and be tested with fake adapters. |
| `drive_report.py` | `run_athena`, `ask_model`, `load_glossary` | Unchanged | Existing report code, reused under its current names. Only `run_athena` changes, with the new optional `with_bytes` parameter. |
| `config.py`, `.env.example` | Settings listed under Types, enumerations and constants | n/a | Keeps bucket names, region and price out of the code. |

## Design

Classes sit only at the edges, where a service can be swapped or faked. The pipeline steps are plain functions that receive those objects as arguments.

### Steps

1. When the Streamlit page opens, it calls `build_ask_dependencies` once per session. This function creates the Athena, LLM and S3 adapters and builds the Schema Context.
2. The user types a question on the page, and the page passes it to `answer_user_question`.
3. `generate_sql_from_question` asks the LLM to write an Athena SQL query for the question. If the data cannot answer the question, the run ends with the status `no_sql`.
4. `validate_sql_query` checks the query against the G1 rules and adds a LIMIT if needed. If the query breaks a rule, the run ends with the status `rejected`.
5. `AthenaQueryRunner` runs the query in the `drivestats_query_workgroup` workgroup and returns the result rows, the bytes scanned and the cost. If Athena stops the query, for example at the G2 Scan Cap, the run ends with the status `stopped`.
6. `generate_answer_from_rows` sends the question, the SQL query and up to `max_result_rows` rows to the LLM, which writes the answer and a one-sentence explanation of the query. The run ends with the status `ok`.
7. The page shows the Results View to the user.
8. `S3QueryHistoryStore` saves the Query History record of the run to S3, whatever the status.

### Call sequence

```mermaid
sequenceDiagram
    actor User
    participant Page as ask.py
    participant Fac as ask_factory.py
    participant Ask as ask_drivestats.py
    participant Ad as adapters.py
    participant Rep as drive_report.py
    participant AWS as LLM / Athena / S3
    Page->>Fac: build_ask_dependencies() (cached per session)
    Fac->>Ad: create AthenaQueryRunner, LLM client, S3QueryHistoryStore
    Ad-->>Fac: query_runner, llm_client, history_store
    Fac->>Ask: build_schema_context(sql_dir, smart_attributes_csv_path)
    Ask->>Rep: load_glossary(smart_csv, smart_ids)
    Rep-->>Ask: glossary text
    Ask-->>Fac: schema_context
    Fac-->>Page: query_runner, llm_client, history_store, schema_context, max_result_rows
    User->>Page: question
    Page->>Ask: answer_user_question(query_runner, llm_client, user_question, schema_context, max_result_rows)
    Ask->>Ask: generate_sql_from_question(llm_client, user_question, schema_context)
    Ask->>Ad: llm_client.generate_reply(system_prompt, user_prompt, max_reply_tokens)
    Ad->>Rep: ask_model(...)
    Rep->>AWS: Converse or messages.create
    AWS-->>Rep: reply
    Rep-->>Ad: reply text
    Ad-->>Ask: llm_reply
    Ask->>Ask: extract_tagged_text(llm_reply, SQL_TAG_NAME)
    Note over Ask: returns {sql_query, sql_assumption, no_sql_reason}
    alt no SQL
        Ask-->>Page: ask_result, status NO_SQL
    else SQL returned
        Ask->>Ask: validate_sql_query(sql_query, max_result_rows)
        Note over Ask: returns (validated_sql_query, rejection_reason)
        alt rejected by G1
            Ask-->>Page: ask_result, status REJECTED
        else passes G1
            Ask->>Ad: query_runner.run_query(validated_sql_query)
            Ad->>Rep: run_athena(..., with_bytes=True)
            Rep->>AWS: StartQueryExecution, GetQueryExecution, GetQueryResults
            alt stopped by G2
                AWS-->>Rep: query CANCELLED, "Bytes scanned limit was exceeded"
                Rep-->>Ad: RuntimeError
                Ad-->>Ask: AthenaQueryStoppedError
                Ask-->>Page: ask_result, status STOPPED
            else failed for another reason
                AWS-->>Rep: query FAILED
                Rep-->>Ad: RuntimeError
                Ad-->>Ask: RuntimeError
                Ask-->>Page: ask_result, status FAILED
            else succeeded
                AWS-->>Rep: rows, bytes scanned
                Rep-->>Ad: (rows, bytes_scanned)
                Ad-->>Ask: AthenaQueryResult(result_rows, bytes_scanned, cost_usd)
                Ask->>Ask: generate_answer_from_rows(llm_client, user_question, sql_query, result_rows, max_result_rows)
                Ask->>Ad: llm_client.generate_reply(...)
                Ad->>Rep: ask_model(...)
                Rep->>AWS: Converse or messages.create
                AWS-->>Rep: reply
                Rep-->>Ad: reply text
                Ad-->>Ask: llm_reply
                Note over Ask: returns {answer_text, query_explanation}
                Ask-->>Page: ask_result, status OK
            end
        end
    end
    Page-->>User: Results View
    Page->>Ad: history_store.save_query_record(ask_result)
    Ad->>AWS: S3 PutObject
    AWS-->>Ad: ok
    Ad-->>Page: record_s3_key
```

Every path ends with a Results View and a Query History record, including when no query runs, so rejected or stopped questions can become evaluation test cases.

### Class diagram

```mermaid
classDiagram
    direction LR
    class AthenaQueryRunner {
        -athena_client
        -workgroup_name
        -price_usd_per_tb
        -query_timeout_seconds
        -results_s3_location
        +run_query(sql_query) AthenaQueryResult
        -_calculate_cost_usd(bytes_scanned) float
    }
    class AthenaQueryResult {
        <<dataclass>>
        +result_rows
        +bytes_scanned
        +cost_usd
    }
    class AthenaQueryStoppedError {
        <<exception>>
    }
    class BedrockLlmClient {
        +provider: LlmProvider
        +model_id
        +generate_reply(system_prompt, user_prompt, max_reply_tokens) str
    }
    class AnthropicLlmClient {
        +provider: LlmProvider
        +model_id
        +generate_reply(system_prompt, user_prompt, max_reply_tokens) str
    }
    class S3QueryHistoryStore {
        -s3_client
        -bucket_name
        -history_prefix
        +save_query_record(ask_result) str
        -_build_record_key(asked_at_utc) str
    }
    class AskStatus {
        <<enumeration>>
        OK
        NO_SQL
        REJECTED
        STOPPED
        FAILED
    }
    class LlmProvider {
        <<enumeration>>
        BEDROCK
        ANTHROPIC
    }
    class ask_drivestats {
        <<module>>
        +answer_user_question(...) dict
        +generate_sql_from_question(...) dict
        +validate_sql_query(...) tuple
        +generate_answer_from_rows(...) dict
    }
    class ask_factory {
        <<module>>
        +build_ask_dependencies() tuple
    }
    ask_factory ..> AthenaQueryRunner : creates
    ask_factory ..> BedrockLlmClient : creates
    ask_factory ..> AnthropicLlmClient : creates
    ask_factory ..> S3QueryHistoryStore : creates
    ask_drivestats ..> AthenaQueryRunner : uses
    ask_drivestats ..> BedrockLlmClient : uses
    ask_drivestats ..> AnthropicLlmClient : uses
    ask_drivestats ..> AskStatus : sets
    AthenaQueryRunner ..> AthenaQueryResult : returns
    AthenaQueryRunner ..> AthenaQueryStoppedError : raises
    BedrockLlmClient ..> LlmProvider
    AnthropicLlmClient ..> LlmProvider
```

`BedrockLlmClient` and `AnthropicLlmClient` have the same methods, so `ask_drivestats.py` uses either one without knowing which. No `Protocol` is declared; a fake with the same methods works in tests.

## Types, enumerations and constants

### Data structures (`ask_types.py`)

| Dataclass |  |  |
| --- | --- | --- |
| Name | `AthenaQueryResult` |  |
| Description | Returned by `AthenaQueryRunner.run_query`. |  |
| Fields |  |  |
|  | `result_rows` | Result rows, each a dict of column name to value. |
|  | `bytes_scanned` | Bytes Athena scanned. |
|  | `cost_usd` | Cost of the query in US dollars. |

| Exception |  |  |
| --- | --- | --- |
| Name | `AthenaQueryStoppedError` |  |
| Description | Raised by `AthenaQueryRunner.run_query` when `run_athena` raises a RuntimeError because Athena marked the query `CANCELLED` with the reason `Bytes scanned limit was exceeded`, which is how the G2 Scan Cap stops a query. `answer_user_question` turns it into `AskStatus.STOPPED`. |  |

The dicts returned by the pipeline functions are listed with each function under Reference.

### Enumerations (`ask_types.py`)

Both are `str` enums, so their values are written to the Query History record as plain text.

| Enum | `AskStatus` |
| --- | --- |
| `OK` = `ok` | The query ran and the LLM answered. |
| `NO_SQL` = `no_sql` | The data cannot answer the question, so no query was written. |
| `REJECTED` = `rejected` | The G1 SQL Validator rejected the query. |
| `STOPPED` = `stopped` | Athena stopped the query, for example at the G2 Scan Cap. |
| `FAILED` = `failed` | Athena failed the query for another reason, such as a misspelt column. New in build step 4. |

| Enum | `LlmProvider` |
| --- | --- |
| `BEDROCK` = `bedrock` | Amazon Bedrock. |
| `ANTHROPIC` = `anthropic` | Claude API. |

### Constants

| Name | Value | Module | Description |
| --- | --- | --- | --- |
| `ALLOWED_TABLE_NAME` | `db_smart_logs.drivestats` | `ask_drivestats.py` | The only table G1 lets a query read. A constant, because it is part of the design and not a private setting. |
| `SQL_DIALECT` | `trino` | `ask_drivestats.py` | sqlglot dialect used to parse Athena SQL. |
| `SQL_TAG_NAME` | `sql` | `ask_drivestats.py` | Tag around the SQL query in the LLM reply. |
| `ASSUMPTION_TAG_NAME` | `assumption` | `ask_drivestats.py` | Tag around the assumption note in the LLM reply. |
| `MIN_BILLED_BYTES` | 10 MB | `adapters.py` | Smallest scan Athena charges for; smaller scans are rounded up. |

### Settings (`config.py`, `.env.example`)

Read only by `ask_factory.py`.

| Name | Used by | Description |
| --- | --- | --- |
| `ASK_AWS_PROFILE` | `build_ask_dependencies` | AWS profile that acts as the app's role, `drivestats-query`. When it is empty, the question page refuses to start, so LLM-written SQL never runs without the G3 Access Policy. New. |
| `ASK_WORKGROUP` | `AthenaQueryRunner` | Athena workgroup, `drivestats_query_workgroup`. New. |
| `ATHENA_PRICE_PER_TB` | `AthenaQueryRunner` | Athena price in US dollars per terabyte. New. |
| `ASK_MAX_ROWS` | `validate_sql_query`, `generate_answer_from_rows` | LIMIT added by G1 and the most rows sent to the LLM; default 50. New. |
| `ASK_PREFIX` | `S3QueryHistoryStore` | Query History folder, `asks/drivestats/`. New. |
| `BUCKET` | `S3QueryHistoryStore` | Bucket name. Existing. |
| `LLM_PROVIDER` | `build_ask_dependencies` | Chooses `BedrockLlmClient` or `AnthropicLlmClient`. Existing. |
| `SQL_DIR` | `build_schema_context` | Folder holding the Athena SQL files. Existing. |

The model ID comes from the existing setting `BEDROCK_MODEL_ID` or `ANTHROPIC_MODEL_ID`, depending on `LLM_PROVIDER`, and `build_ask_dependencies` passes it to the LLM client.

## Reference

### Adapter classes (`adapters.py`)

#### `AthenaQueryRunner`

| Class |  |  |
| --- | --- | --- |
| Name | `AthenaQueryRunner(athena_client, workgroup_name, price_usd_per_tb, query_timeout_seconds, results_s3_location=None)` |  |
| Description | Query Runner. Holds the Athena client and its settings. |  |
| Parameters |  |  |
|  | `athena_client` | boto3 Athena client. |
|  | `workgroup_name` | Athena workgroup, `ASK_WORKGROUP`. |
|  | `price_usd_per_tb` | Athena price in US dollars per terabyte, `ATHENA_PRICE_PER_TB`. |
|  | `query_timeout_seconds` | How long to wait for a query. |
|  | `results_s3_location` | S3 location for results; None uses the workgroup's setting. |

| Method |  |  |
| --- | --- | --- |
| Name | `run_query(sql_query)` |  |
| Description | Runs one query through `run_athena(..., with_bytes=True)` and adds the cost. Returns an `AthenaQueryResult`. |  |
| Parameters |  |  |
|  | `sql_query` | Validated query from `validate_sql_query`. |
| Returns |  |  |
|  | `result_rows` | Result rows, each a dict of column name to value. |
|  | `bytes_scanned` | Bytes Athena scanned. |
|  | `cost_usd` | Cost of the query in US dollars. |
| Raises |  |  |
|  | `AthenaQueryStoppedError` | When Athena marks the query `CANCELLED` with the reason `Bytes scanned limit was exceeded`, which means the G2 Scan Cap stopped it. |

| Method |  |  |
| --- | --- | --- |
| Name | `_calculate_cost_usd(bytes_scanned)` |  |
| Description | Calculates the cost of one query, rounding scans below `MIN_BILLED_BYTES` up to it. |  |
| Parameters |  |  |
|  | `bytes_scanned` | Bytes Athena scanned. |
| Returns |  |  |
|  | `cost_usd` | `float`. Cost in US dollars, e.g. 0.0021. |

#### `BedrockLlmClient` and `AnthropicLlmClient`

One class per LLM provider, with the same methods. `build_ask_dependencies` picks one from `LLM_PROVIDER`.

| Class |  |  |
| --- | --- | --- |
| Name | `BedrockLlmClient(llm_client, model_id)` / `AnthropicLlmClient(llm_client, model_id)` |  |
| Description | Sends messages to one LLM provider. |  |
| Parameters |  |  |
|  | `llm_client` | Bedrock runtime client or Claude API client. |
|  | `model_id` | Model ID for that provider. |
| Attributes |  |  |
|  | `provider` | `LlmProvider.BEDROCK` or `LlmProvider.ANTHROPIC`; copied into the Query History record. |
|  | `model_id` | The model ID; copied into the Query History record. |

| Method |  |  |
| --- | --- | --- |
| Name | `generate_reply(system_prompt, user_prompt, max_reply_tokens)` |  |
| Description | Sends one message through `ask_model` with this class's provider and model ID. |  |
| Parameters |  |  |
|  | `system_prompt` | Instructions for the LLM. |
|  | `user_prompt` | User message. |
|  | `max_reply_tokens` | Longest reply allowed. |
| Returns |  |  |
|  | `llm_reply` | `str`. Reply text of the LLM. |

#### `S3QueryHistoryStore`

| Class |  |  |
| --- | --- | --- |
| Name | `S3QueryHistoryStore(s3_client, bucket_name, history_prefix)` |  |
| Description | Query History. Writes one JSON record per run. |  |
| Parameters |  |  |
|  | `s3_client` | boto3 S3 client. |
|  | `bucket_name` | Bucket name, `BUCKET`. |
|  | `history_prefix` | Folder in the bucket, `ASK_PREFIX`. |

| Method |  |  |
| --- | --- | --- |
| Name | `save_query_record(ask_result)` |  |
| Description | Copies only the Query History record fields from the result and writes them with `PutObject`, so the answer and result rows are not stored. |  |
| Parameters |  |  |
|  | `ask_result` | Dict returned by `answer_user_question`. |
| Returns |  |  |
|  | `record_s3_key` | `str`. S3 key of the saved record, e.g. `asks/drivestats/2026-12-11T14-03-22Z.json`. |

| Method |  |  |
| --- | --- | --- |
| Name | `_build_record_key(asked_at_utc)` |  |
| Description | Builds the S3 key from the run time. Colons become dashes, because colons in S3 keys cause problems in some tools. |  |
| Parameters |  |  |
|  | `asked_at_utc` | UTC time of the run. |
| Returns |  |  |
|  | `record_s3_key` | `str`. The S3 key, e.g. `asks/drivestats/2026-12-11T14-03-22Z.json`. |

### Pipeline functions (`ask_drivestats.py`)

#### `build_schema_context`

| Function |  |  |
| --- | --- | --- |
| Name | `build_schema_context(sql_dir, smart_attributes_csv_path)` |  |
| Description | Builds the Schema Context from `07_create_drivestats.sql`: the core columns, the partition columns `year` and `month`, and the SMART columns. Adds the definitions of AFR, a drive-day and the failure flag, the SMART glossary from `load_glossary`, and queries 10 to 13 as worked examples of the AFR formula, `COUNT_IF` and partition filters. Removes the DDL's `LOCATION` line, so the bucket name never reaches the LLM. Called once per session. |  |
| Parameters |  |  |
|  | `sql_dir` | Folder holding the Athena SQL files, `SQL_DIR`. |
|  | `smart_attributes_csv_path` | Path of `docs/smart_attributes.csv`. |
| Returns |  |  |
|  | `schema_context` | `str`. The Schema Context as one text string. |

#### `answer_user_question`

| Function |  |  |
| --- | --- | --- |
| Name | `answer_user_question(query_runner, llm_client, user_question, schema_context, max_result_rows)` |  |
| Description | Runs one question through `generate_sql_from_question`, `validate_sql_query`, `query_runner.run_query` and `generate_answer_from_rows`, in that order. Stops at the first step that cannot continue and records the reason, so the Results View can always show what happened. Returns a dict (`ask_result`); when `status` is not `AskStatus.OK`, keys for later steps hold None. |  |
| Parameters |  |  |
|  | `query_runner` | An `AthenaQueryRunner`, or a fake with a `run_query(sql_query)` method. |
|  | `llm_client` | A `BedrockLlmClient` or `AnthropicLlmClient`, or a fake with a `generate_reply(...)` method. |
|  | `user_question` | Text the user typed. |
|  | `schema_context` | Output of `build_schema_context`. |
|  | `max_result_rows` | LIMIT added by G1 and the most rows sent to the LLM, `ASK_MAX_ROWS`. |
| Returns |  |  |
|  | `user_question` | The user's question. |
|  | `asked_at_utc` | UTC time of the run. |
|  | `status` | An `AskStatus` value. |
|  | `failure_reason` | Why the run stopped; None when `OK`. |
|  | `sql_query` | The SQL query. |
|  | `sql_assumption` | The LLM's note of any assumption about the question. |
|  | `result_rows` | Result rows. |
|  | `bytes_scanned` | Bytes Athena scanned. |
|  | `cost_usd` | Cost of the query, from `AthenaQueryResult`. |
|  | `answer_text` | Plain-language answer. |
|  | `query_explanation` | One sentence about what the query did. |
|  | `llm_model_id` | `llm_client.model_id`. |
|  | `llm_provider` | `llm_client.provider`. |

#### `generate_sql_from_question`

| Function |  |  |
| --- | --- | --- |
| Name | `generate_sql_from_question(llm_client, user_question, schema_context)` |  |
| Description | SQL Writer. Sends the question and the Schema Context through `llm_client.generate_reply`, asking for the query inside `SQL_TAG_NAME` tags and the assumption inside `ASSUMPTION_TAG_NAME` tags. For a question about "last year" the assumption might be "I assumed that last year means 2025". If the table cannot answer the question, such as one about drive prices, it returns no query and passes on the LLM's explanation. Returns a dict. |  |
| Parameters |  |  |
|  | `llm_client` | LLM client adapter. |
|  | `user_question` | The user's question. |
|  | `schema_context` | The Schema Context. |
| Returns |  |  |
|  | `sql_query` | The SQL query; None when the data cannot answer the question. |
|  | `sql_assumption` | One-sentence note of any assumption. |
|  | `no_sql_reason` | The LLM's explanation when `sql_query` is None. |

#### `validate_sql_query`

| Function |  |  |
| --- | --- | --- |
| Name | `validate_sql_query(sql_query, max_result_rows)` |  |
| Description | G1 SQL Validator. Parses the query with sqlglot in `SQL_DIALECT` and applies the G1 rules against `ALLOWED_TABLE_NAME`. Returns a tuple. |  |
| Parameters |  |  |
|  | `sql_query` | Query from `generate_sql_from_question`. |
|  | `max_result_rows` | LIMIT added when the query has none. |
| Returns |  |  |
|  | `validated_sql_query` | The query with a LIMIT added if needed; None when rejected. |
|  | `rejection_reason` | None when the query passes; otherwise the rule it broke, e.g. "The query does not filter on year." |

#### `generate_answer_from_rows`

| Function |  |  |
| --- | --- | --- |
| Name | `generate_answer_from_rows(llm_client, user_question, sql_query, result_rows, max_result_rows)` |  |
| Description | Answer Writer. Sends the question, the SQL query and the first `max_result_rows` rows through `llm_client.generate_reply`. Its system prompt follows the report's SYSTEM\_RULES: use only numbers from the rows, and do not name columns or fact keys. Returns a dict. |  |
| Parameters |  |  |
|  | `llm_client` | LLM client adapter. |
|  | `user_question` | The user's question. |
|  | `sql_query` | The query that ran. |
|  | `result_rows` | List of result rows. |
|  | `max_result_rows` | Most rows sent to the LLM. |
| Returns |  |  |
|  | `answer_text` | Plain-language answer. |
|  | `query_explanation` | One sentence about what the query did. |

#### `extract_tagged_text`

| Function |  |  |
| --- | --- | --- |
| Name | `extract_tagged_text(llm_reply, tag_name)` |  |
| Description | Returns the text between an opening tag and its closing tag, e.g. `'<sql>SELECT 1</sql>'` → `'SELECT 1'`. Used by `generate_sql_from_question` and `generate_answer_from_rows`, so replies are read the same way for both LLM clients. |  |
| Parameters |  |  |
|  | `llm_reply` | An LLM reply. |
|  | `tag_name` | Tag name, e.g. `SQL_TAG_NAME`. |
| Returns |  |  |
|  | `tagged_text` | `str` or None. Text inside the tag with spaces trimmed; None if the tag is missing. |

### Wiring (`ask_factory.py`)

#### `build_ask_dependencies`

| Function |  |  |
| --- | --- | --- |
| Name | `build_ask_dependencies()` |  |
| Description | Reads `config`, creates the boto3 clients and the adapters, picks `BedrockLlmClient` or `AnthropicLlmClient` from `LLM_PROVIDER`, and builds the Schema Context. The page wraps it in `st.cache_resource`, so it runs once per session. A later Lambda handler calls the same function. Returns a tuple. |  |
| Parameters |  |  |
|  | none | All settings come from `config`. |
| Returns |  |  |
|  | `query_runner` | `AthenaQueryRunner` for `ASK_WORKGROUP` at `ATHENA_PRICE_PER_TB`. |
|  | `llm_client` | `BedrockLlmClient` or `AnthropicLlmClient`. |
|  | `history_store` | `S3QueryHistoryStore` for `BUCKET` and `ASK_PREFIX`. |
|  | `schema_context` | Output of `build_schema_context`. |
|  | `max_result_rows` | `ASK_MAX_ROWS`. |

### Reused functions from `drive_report.py`

These keep their current names and parameters, so the quarterly report does not change.

#### `run_athena`

| Function |  |  |
| --- | --- | --- |
| Name | `run_athena(athena, sql, workgroup, output_location, timeout_seconds, with_bytes=False, database=None)` |  |
| Description | Runs one query, waits for it to finish and reads all result pages. Only `AthenaQueryRunner.run_query` calls it in this feature. The new `with_bytes` parameter also reads `Statistics.DataScannedInBytes`. Returns a list of rows, or a tuple when `with_bytes` is True. |  |
| Parameters |  |  |
|  | `athena` | boto3 Athena client. |
|  | `sql` | Query text. |
|  | `workgroup` | Athena workgroup. |
|  | `output_location` | S3 location for results; None uses the workgroup's setting. |
|  | `timeout_seconds` | How long to wait for the query. |
|  | `with_bytes` | New. When True, also returns the bytes scanned. Default False. |
|  | `database` | New. When set, Athena runs the query with `QueryExecutionContext` set to the catalog `AwsDataCatalog` and this database, so a table name without a database resolves there. `AthenaQueryRunner` passes `db_smart_logs`. Default None, which keeps the current behaviour for the quarterly report. |
| Returns |  |  |
|  | `rows` | `list[dict]`. Result rows, each a dict of column name to value. |
|  | `bytes_scanned` | Bytes Athena scanned; only when `with_bytes` is True. |
| Raises |  |  |
|  | `RuntimeError` | When Athena marks the query `FAILED` or `CANCELLED`. The message holds the state and Athena's reason, e.g. `Athena query CANCELLED: Bytes scanned limit was exceeded`. |

#### `ask_model`

| Function |  |  |
| --- | --- | --- |
| Name | `ask_model(client, provider, model_id, system, prompt, max_tokens)` |  |
| Description | Sends one message to the chosen provider and returns the reply. Only the LLM client adapters call it in this feature. Used unchanged. |  |
| Parameters |  |  |
|  | `client` | LLM client. |
|  | `provider` | `bedrock` or `anthropic`. |
|  | `model_id` | Model ID. |
|  | `system` | Instructions for the LLM. |
|  | `prompt` | User message. |
|  | `max_tokens` | Longest reply allowed. |
| Returns |  |  |
|  | reply text | `str`. Reply text of the LLM. |

#### `load_glossary`

| Function |  |  |
| --- | --- | --- |
| Name | `load_glossary(smart_csv, smart_ids)` |  |
| Description | Returns one line per SMART attribute with its name and meaning. `build_schema_context` calls it with every SMART ID in the table. Used unchanged. |  |
| Parameters |  |  |
|  | `smart_csv` | Path of `docs/smart_attributes.csv`. |
|  | `smart_ids` | List of SMART IDs to include. |
| Returns |  |  |
|  | glossary text | `str`. The glossary, one line per attribute. |

### AWS and LLM service calls

The G3 Access Policy allows exactly these calls and no others.

| Service call | Called by | What it does |
| --- | --- | --- |
| Athena `StartQueryExecution`, `GetQueryExecution`, `GetQueryResults` | `run_athena`, via `AthenaQueryRunner.run_query` | Starts the query in `drivestats_query_workgroup`, waits for it, reads the bytes scanned and the result rows. |
| Bedrock `Converse` or Claude API `messages.create` | `ask_model`, via `generate_reply` | Sends one message to the LLM and returns its reply. |
| S3 `PutObject` | `S3QueryHistoryStore.save_query_record` | Writes one Query History record under `asks/drivestats/`. |

## Decisions

| Question | Component | Decision |
| --- | --- | --- |
| How should Athena, LLM and S3 access be organised? | Query Runner, SQL Writer, Answer Writer, Query History | One adapter class per external service in `adapters.py`. The pipeline steps stay as functions that receive the adapters as arguments, and there is no service class. This keeps providers swappable and tests free of boto3, with fewer classes than a full ports-and-adapters design. |
| Which file reads the settings? | All | Only `ask_factory.py` imports `config`. The page and the pipeline get everything they need from `build_ask_dependencies`. |
| Where should the user type their question? | Question Input, Results View | The feature is a second page in the existing Streamlit app, so that users find the report and the question page in one place. |
| Should the user be able to ask follow-up questions? | SQL Writer | In version 1, each question is answered on its own. Version 2 can support follow-up questions by sending the previous question and SQL query to the LLM along with the new question. |
| How much data should one query be allowed to scan? | Security Guardrails (G2) | Each query is capped at 1 GB, which costs about half a US cent at $5 per terabyte. Because Parquet lets Athena read only the columns a query needs, a question about one quarter scans far less than 1 GB. A larger cap would only allow more expensive mistakes. The price must be checked for the region and set in `ATHENA_PRICE_PER_TB`. |
| Which identity should the app use for AWS? | Security Guardrails (G3) | The app uses the `drivestats-query` profile, which acts as `drivestats_query_role`, so the G3 Access Policy limits what any query can do even if G1 has a bug. Your own IAM user stays for setup work only. |
| Should the user confirm the query before it runs? | Query Runner | Queries run without a confirmation step, because the Results View shows the SQL query with the results and the G2 Scan Cap already limits the cost. |
| How many result rows should be sent to the LLM? | Answer Writer | At most 50 rows are sent to the LLM. The Results View still shows the full result table to the user. |
| Should past questions be stored? | Query History | Each run is saved to S3, so that costs can be tracked and past questions can be used for evaluation. |

Decision for build step 4: the test in build step 3 showed that the G2 Scan Cap ends a query with the state `CANCELLED` and the reason `Bytes scanned limit was exceeded`. `AthenaQueryRunner` raises `AthenaQueryStoppedError` only when the RuntimeError holds that reason, because a user pressing stop also gives `CANCELLED`. Any other Athena failure, such as a misspelt column, reaches `answer_user_question` as a RuntimeError, which ends the run with the new `AskStatus` member `failed` and Athena's reason in `failure_reason`. Every run therefore still ends with a Query History record.

## Build steps

Each step ends with a review before the next step starts.

1. **Types, Schema Context, LLM clients and SQL Writer.** Write `ask_types.py` (`AskStatus`, `LlmProvider`, `AthenaQueryResult`, `AthenaQueryStoppedError`), `build_schema_context`, `BedrockLlmClient`, `AnthropicLlmClient`, `generate_sql_from_question` and `extract_tagged_text`. Then run them on 10 sample questions and read the generated SQL queries without running them, to check that the LLM writes sensible queries before anything is sent to Athena.
2. **Security Guardrails, G1 SQL Validator.** Write `validate_sql_query` and its tests. The tests should confirm that the validator rejects DROP and INSERT statements, multiple statements, other tables, queries without a year filter, `SELECT *` and queries that hide statements in SQL comments.
3. **Security Guardrails, G2 Scan Cap and G3 Access Policy.** Create the Athena workgroup with the scan cap and the IAM policy for the app's role. This step creates AWS resources, so it needs a go-ahead before it starts. Done: the resources are listed under AWS resources, and `test_aws_setup.py` checks them.
4. **Query Runner and Answer Writer.** First, apply the G1 hardening items from the security review of build steps 1 to 3. The details are kept in a local notes file outside the repository. (1) `validate_sql_query` is tightened as the notes describe, and each case in the notes becomes a test that must be rejected. (2) `run_athena` gets the optional `database` parameter, and `AthenaQueryRunner` passes `db_smart_logs`, so Athena runs each query with `QueryExecutionContext={"Catalog": "AwsDataCatalog", "Database": "db_smart_logs"}`. The quarterly report does not pass it and keeps its current behaviour. Then add the `with_bytes` parameter to `run_athena`, and check that the quarterly report still runs. Write `AthenaQueryRunner`, `generate_answer_from_rows` and `answer_user_question`, and test `answer_user_question` with fake adapters. Then test the full path from question to answer from the command line, before any UI is built.
5. **Wiring, Question Input, Results View and Query History.** Write `S3QueryHistoryStore` and `build_ask_dependencies`. Build the Streamlit page that takes the question, shows the results and saves each run to S3.
6. **Evaluation and documentation.** Write 15 to 20 test questions whose correct answers are known, some of them taken from the 2025Q1 report facts. Run each test question and record whether the answer was correct and how many bytes the query scanned, using the Query History record format. Then add a section about this feature to the README.

### Review points for build step 4

The review at the end of build step 4 checks the points below, in addition to its row in the test plan. They come from the security reviews of build steps 1 to 3 and from the manual check of the SQL Writer.

| Area | What the review checks | Why |
| --- | --- | --- |
| G1 SQL Validator | Every hardening item in the local security notes is fixed and has a test that must be rejected. | The details of the weaknesses are kept out of the repository. |
| Query Runner | `AthenaQueryRunner` passes `db_smart_logs` as the database, so `run_athena` sends `QueryExecutionContext` with the catalog `AwsDataCatalog`. | Every query then runs against the `db_smart_logs` database. |
| Query Runner | Only a `CANCELLED` query with the reason `Bytes scanned limit was exceeded` becomes `AskStatus.STOPPED`, and any other Athena failure becomes `AskStatus.FAILED` with Athena's reason. | A user pressing stop also gives `CANCELLED`, and errors such as a misspelt column are not stops. |
| G3 Access Policy | Decided: `build_ask_dependencies` refuses to start the question page when `ASK_AWS_PROFILE` is empty. It is built in build step 5, and its test is in that step's row of the test plan. | The question page should always run as the app's role. |
| SQL Writer | The three command-line questions are read for `LIMIT 1` hiding tied answers and for the 50,000 drive-day threshold from the example queries copied into questions about a full year. | These queries pass G1 but can give a wrong or incomplete answer. |
| Answer Writer | Every number in each answer is checked against the result rows. | The Answer Writer must use only numbers from the rows. |
| Cost | The bytes scanned and the cost of the three command-line questions are recorded. | This confirms that a question about one quarter stays far below the 1 GB G2 Scan Cap. |
| Security review | `/security-review` runs on the build step 4 changes before they are pushed. | Build step 4 is the first step that runs LLM-written SQL in Athena. |

## Test plan

Each build step is reviewed against its row below before the next step starts. Automated tests run with pytest from `code/tests/` and use fake adapters and dummy clients, so they never call AWS or the LLM. The one exception is `test_aws_setup.py`, which checks the real AWS setup and is skipped unless `RUN_AWS_TESTS=1` is set. Manual checks call real services, so each one needs a go-ahead and a cost estimate before it runs.

| Build step | Automated tests (fake adapters, no real services) | Manual checks (real services) | The step passes when |
| --- | --- | --- | --- |
| 1. Types, Schema Context, LLM clients and SQL Writer | `AskStatus` and `LlmProvider` values equal the plain strings `ok`, `no_sql`, `rejected`, `stopped`, `bedrock` and `anthropic`. `build_schema_context`, run on the real SQL files, contains `year`, `month`, a SMART column name and the AFR definition, and contains no `LOCATION` line and no `s3://` path. `extract_tagged_text` returns the trimmed text inside a tag and returns None when the tag is missing. With a fake LLM client that returns a canned reply, `generate_sql_from_question` returns the SQL query and the assumption, and for a "cannot answer" reply it returns no query and the reason. With a dummy client, `BedrockLlmClient` and `AnthropicLlmClient` pass their provider and model ID to `ask_model`. | The SQL Writer runs on 10 sample questions with the real LLM, and a reviewer reads each generated query without running it. | All automated tests pass. Each of the 10 queries reads only `drivestats`, filters on `year`, and uses the project's AFR formula where the question asks about AFR. |
| 2. G1 SQL Validator | `validate_sql_query` accepts a single `SELECT` and a `WITH` query that read `drivestats` and filter on `year`. It adds a LIMIT of `max_result_rows` when the query has none. It rejects DROP, INSERT, several statements, another table, a join or subquery on another table, a query without a `year` filter, `SELECT *`, and a statement hidden in a SQL comment. Every rejection returns None as the query and a non-empty `rejection_reason`. | None, because the validator calls no service. | Every accepted and every rejected case behaves as listed. |
| 3. G2 Scan Cap and G3 Access Policy | None of the default tests, because this step creates AWS resources and no code. `test_aws_setup.py` holds the manual checks as tests that run only with `RUN_AWS_TESTS=1`. | The `drivestats-query` profile acts as `drivestats_query_role`. The workgroup settings show a 1 GB scan cap, "override client-side settings" turned on and results under `athena_results/drivestats_query/`. Using the role, a small query on `drivestats` in `drivestats_query_workgroup` succeeds. A query in another workgroup, a query on another table (`smart_log`), a `CREATE TABLE` statement and an S3 write outside the allowed folders are all denied. A temporary workgroup with a 10 MB cap, the smallest Athena allows, shows the exact state and reason of a stopped query, which `AthenaQueryRunner` needs. | Each allowed call succeeds and each other call is denied. The stopped-query state `CANCELLED` and reason `Bytes scanned limit was exceeded` are recorded for build step 4. |
| 4. Query Runner and Answer Writer | With a dummy Athena client, `run_athena` with `with_bytes=True` returns the rows and the bytes scanned, and with the default it returns only the rows, as before. With `database` set, `run_athena` sends `QueryExecutionContext` with the catalog `AwsDataCatalog` and that database, and without it sends no `QueryExecutionContext`. `AthenaQueryRunner` passes `db_smart_logs` as the database, charges `MIN_BILLED_BYTES` for a smaller scan, and calculates the cost of a larger scan from `price_usd_per_tb`. It raises `AthenaQueryStoppedError` only for the reason `Bytes scanned limit was exceeded` and passes any other RuntimeError on. `AskStatus.FAILED` equals the plain string `failed`. `validate_sql_query` rejects every case in the local security notes and still accepts the valid queries from build step 2. `generate_answer_from_rows` sends at most `max_result_rows` rows, and its system prompt contains the rule to use only numbers from the rows. With fakes, `answer_user_question` covers the five paths `no_sql`, `rejected`, `stopped`, `failed` and `ok`. On every path except `ok` the later keys hold None and the query runner or the second LLM call is not made where it is not needed. | The quarterly report runs for 2025Q1, and its facts match the saved facts in `reports/drivestats/2025Q1_facts.json`. Three sample questions run end to end from the command line. | All automated tests pass, the 2025Q1 report facts are unchanged, and the three questions return an answer, a query, rows and a cost. The G1 SQL Validator rejects every case in the local security notes. |
| 5. Wiring, Question Input, Results View and Query History | With a dummy S3 client, `save_query_record` writes exactly the nine record fields, with `status` and `llm_provider` as plain text, and writes no `answer_text` or `result_rows`. `_build_record_key` turns 2026-12-11 14:03:22 UTC into `asks/drivestats/2026-12-11T14-03-22Z.json`. With test settings, `build_ask_dependencies` returns `BedrockLlmClient` for `bedrock` and `AnthropicLlmClient` for `anthropic`. With `ASK_AWS_PROFILE` empty, `build_ask_dependencies` raises an error and creates no clients. | On the Streamlit page, one answerable question and one question about drive prices are asked. The Results View is checked, and the two Query History records are opened in S3. | All automated tests pass. The page shows the answer first, then the SQL query, the table and the cost, or the reason when no query ran. Both records are in S3 with the statuses `ok` and `no_sql`. |
| 6. Evaluation and documentation | None, because the evaluation is itself the test of the whole feature. | Each of the 15 to 20 test questions runs once, and its answer is compared with the known correct answer. | Every question has a recorded result, bytes scanned and cost. Every wrong answer is traced to the SQL Writer, the Answer Writer or the question itself. The README section describes the feature with a real example from the run. |

## Risks

| Risk | Component | Mitigation |
| --- | --- | --- |
| The LLM could write a query that runs without error but calculates the wrong thing. For example, it could calculate AFR without the ×365 factor, or count drives instead of drive-days. | SQL Writer | The Schema Context gives the LLM the project's definitions and example queries. The Results View shows the SQL query, so the user can check how the answer was calculated. The evaluation set catches a drop in accuracy when the prompt or model changes. |
| The LLM could write a query that reads many more columns or partitions than it needs, which makes the query slow and expensive. | Security Guardrails | The G1 SQL Validator rejects `SELECT *` and queries without a `year` filter. The G2 Scan Cap stops any query that still scans more than 1 GB. |
| The user could ask a question that the data cannot answer, such as a question about drive prices. | SQL Writer | The SQL Writer tells the user that the table does not contain the answer, instead of writing a query that would return misleading results. |
| The LLM could state numbers in the answer that are not in the result rows. | Answer Writer | The Answer Writer instructs the LLM to use only numbers from the result rows. The Results View shows the result table next to the answer, so the user can check each number. |
