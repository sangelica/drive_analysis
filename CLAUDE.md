# CLAUDE.md

Serverless data lake on AWS for Backblaze Drive Stats (daily SMART snapshots, one row per drive per day): S3 → Parquet → Athena. See [README.md](README.md) for Phase 1 results and setup.

## Current work: Phase 2

The plan is [docs/phase2_plan.md](docs/phase2_plan.md), a copy of the Claude Doc at https://claude.ai/artifact/965206f0-22f0-468e-8a5b-a8cc16841abb. The Doc is the source of truth: re-read it (Claude Docs connector) if the copy may be stale.

Pipeline: EventBridge Scheduler (weekly) → Lambda `check_and_ingest` streams the quarter ZIP to `raw/drivestats/` → Glue Python shell job `convert_quarter.py` writes `curated/drivestats/year=YYYY/month=MM/YYYY-MM-DD.parquet` plus a done-marker in `_manifests/drivestats/` → Athena table `drivestats` with partition projection. Build steps 2.1–2.6.

## Working rules 

- Each plan step ends with a review. Don't push to Git or create AWS resources for the next step without the user's go-ahead.
- I run `git commit` and `git push` myself. Stage files and suggest a commit message, but never commit or push.
- Plans are saved in `docs/` as `phaseN_plan.md`. A plan given in chat is not final until it is saved there.
- Never hard-code the bucket name, account ID or region in code or SQL. Locally it comes from `.env` (`DRIVE_BUCKET`, see [.env.example](.env.example)); Lambda uses environment variables, Glue uses job parameters.
- Cast column types explicitly; never let pandas infer them per file (causes Athena `HIVE_BAD_DATA`). `smart_*` → float64, `failure` → int32, `capacity_bytes` → int64, other non-core columns → string.
- Keep `.env` secret. Never read, print or grep `.env`, because it holds private values such as the API key and the bucket name. Refer to a setting by its name, e.g. "check that `ANTHROPIC_API_KEY` is set in `.env`". To check a setting, show only whether it is set and its length, never its value. [.env.example](.env.example) is safe to read.
- Ask before spending money. Before creating AWS resources or running anything that costs money (Athena scans, Glue runs, LLM calls in a loop), stop and show the block below, then wait for my answer. Run the command only if I say yes. If I run it myself, wait for me to paste the output.

  ```
  About to create/run: <what and why>
  Cost of creating it: <one-off cost, or "nothing">
  Cost when used: <price, typical use and the cap that limits it>
  Command: <the exact command, using setting names such as $ATHENA_OUTPUT, never real values>
  How to remove: <console steps or the delete command>
  Go ahead? I can run it, or you can run it yourself and paste the output here.
  ```

## Code conventions

- Local paths and settings come from [code/scripts/config.py](code/scripts/config.py) (`ROOT`, `CSV_DIR`, `PARQUET_DIR`, `ZIP_DIR`, `BUCKET`, `RAW_PREFIX`, `CURATED_PREFIX`, `CURATED_TEMP_PREFIX`). Don't use `../../` style relative paths.
- Notebooks in `code/scripts/` make `config` importable by walking up from the working directory to `code/` and adding it to `sys.path`.
- Athena SQL lives in `code/athena_sql/`, numbered in run order (`NN_description.sql`); `${DRIVE_BUCKET}` is a placeholder filled at run time.
- Keep the main logic separate from where it runs. Logic modules such as `drive_report.py` and `ask_drivestats.py` have no UI code and do not import `config`. They receive everything they need (clients, model ID, workgroup, paths) as function arguments. Entry points read the settings and pass them in: `run_report.py` and the Streamlit app read them from `config`, a Lambda handler reads them from environment variables, and tests pass in dummy clients. For example, `make_report(athena, llm, quarter, sql_dir, smart_csv, model_id, workgroup, ...)` takes the model ID as an argument, so the same function runs on the command line, in the app, in a Lambda and in tests.
- Reuse existing functions (e.g. `query_athena`, `ask_model` in `drive_report.py`) instead of writing a second version.
- Code that calls an LLM must work with both providers (`LLM_PROVIDER=bedrock` or `anthropic`).
- LLM prompts must tell the model to use only numbers from the data it is given, and not to cite fact names in its output.
- SQL written by an LLM is never run without validation: it must be read-only, use allowed tables only, filter on partitions and have a LIMIT.
- Tests use dummy clients for AWS and the LLM. Tests never call real services.
- Remove debug `print` statements before a commit, unless I ask to keep them.
- Python environment: `.venv/` (Python 3.12), packages pinned in `requirements.txt`. Glue runs Python 3.9 / pandas 1.4.2, so code meant for Glue must work on both.
- I want coding style and structyre to follow code/scripts/zip_to_parquet.py. I don't want fancy coding syntax unless there is a real benefit for performance.
- Comments are concise and high level: one line saying what the step does and why, not how the library works internally. Add a detail only if it's non-obvious.
  - Unfamiliar libraries get a short note on the import line, e.g. `import s3fs  # opens S3 objects like local files`.
  - Where a value has a non-obvious form, show one example, e.g. `# '2016Q1' -> 'raw/drivestats/data_Q1_2016.zip'`.
  - A script's docstring says what it does in general.
  - A comment about setup or a tool option says what the reader must do and why, not just the option's name, e.g. "zip_to_parquet.py must be uploaded to S3 and listed in the job's --extra-py-files, so Glue can import it", not "attached with --extra-py-files".
- Test Driven Development Approach: For every step in the development, create a unit test for each function created. If function is not yet fully completely implemented, create a unit test that fails and will be successful when function's implementation is complete.

## Documentation conventions
- For readmes and documentation, use complete sentences whenever possible. Do not use semicolons to separate phrases in sentences.
- Write each sentence as a complete thought. Name who acts, what it works from, what it does and, where it isn't obvious, why. For example, write "From the text input of the user, the LLM writes the corresponding Athena SQL query that can answer the question from the user", not "The LLM writes one Athena query".
- Description cells in tables are complete sentences that end with a full stop.
- Define a project term the first time a document uses it (e.g. AFR, drive-day, partition projection).
- Give each component one name and use that exact name in the diagram, tables, steps and risks, so a reader can trace it across sections.
- Diagrams are Mermaid blocks inside the Markdown file. Box labels may be short, but the text around the diagram explains each box in full sentences.
- Show examples from real outputs (e.g. `data/sample_reports/`). Never invent numbers. If a real output contains an error, point it out rather than silently fixing it.
- The README starts with what the project produces, linked to a real sample, before setup details.

## Explaining things to me

- When I ask what something does, explain it with a small concrete example, such as sample rows or a sample value.
- When there is a choice to make, give a recommendation and the reason for it, not just a list of options.

## Layout

- `code/scripts/config.py`: local paths and settings
- `code/scripts/`: notebooks (`to_parquet.ipynb`, `zip_to_parquet.ipynb`)
- `code/scripts/drive_report.py`: Bedrock report logic (Athena facts, then Bedrock text). No UI code and no `config` import, so it can move to a Lambda
- `code/app/`: Streamlit app (UI only, calls `drive_report.py`)
- `code/athena_sql/`: Athena DDL and queries
- `data/csv/`, `data/parquet/`, `data/zip/`: local data copies
- `docs/`: plans

## Code Reviews
- Allow accesses (not modifications) when running security-review skill on this codebase.