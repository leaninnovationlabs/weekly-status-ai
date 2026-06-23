# Weekly Summary Generator (Jira + LLM)

Python CLI app to generate weekly team updates from Jira.

## What it does

1. Pulls Jira issues worked by configured team members (via worklog-based JQL).
2. Enriches each issue with summary/description/type/subtask/epic/reporter data.
3. Maps issue work to each team member based on worklog author + date range.
4. Generates an executive summary first, then per-person weekly summaries (LLM-based, configurable max word count).
5. Produces metrics:
   - Unique tickets worked by team member
   - Aggregate unique ticket counts by requester/reporter

Outputs:
- `output/<run_id>/weekly_summary.json`
- `output/<run_id>/weekly_summary.md`
- `output/<run_id>/tickets_worked_by_member.png`
- `output/<run_id>/tickets_requested_by_requester.png`
- `output/<run_id>/jira_api_responses.csv`
- `output/<run_id>/llm_api_responses.csv`

SQLite database (default `output/runs.db`) stores run metadata and Jira API responses in tabular form.

The app also stores a Jira dataset snapshot per effective work week (Monday-Friday). If you rerun for the same week, it reuses that snapshot and skips Jira API redownloads.

Optional: write each run + API logs to Databricks tables in a configured catalog/schema.

Markdown output title is `Data Team Update` and uses long-form dates (e.g., `April 7, 2026`).

## Setup

1. Create and activate a virtual environment.
2. Install dependencies:

```bash
pip install -r requirements.txt
```

This installs charting/timezone support (`matplotlib`, `tzdata`) used by report output.

3. Copy `config.example.yaml` to `config.yaml` and fill values.
4. Create `.env` for secrets (loaded automatically by default).

## Config notes

- `jira.rest_api_version`: use `2` for Jira Server/Data Center by default.
- `jira.auth_mode`: `basic` or `bearer`.
- `jira.ssl_verify`: `true` (recommended), `false` (temporary only), or path to a trusted CA bundle file.
- `jira.team_member_user_ids`: list of Jira user identifiers for your team (Server/Data Center commonly uses user key/name).
- `jira.team_member_output_order`: optional custom output order for team members.
- `jira.ignore_issue_keys`: optional list of Jira keys to exclude from report and metrics.
- `jira.additional_jql`: optional extra filter such as project or label constraints.
- `jira.epic_link_field`: Jira epic link custom field ID (default `customfield_10014`, can vary by instance).
- `report.summary_word_count`: max word count ("up to N words") for executive and per-person summaries.
- `report.email_sections`: optional list of sections to include in downloaded Outlook `.eml` export. If omitted/empty, all sections are included.
- `llm.ssl_verify`: same options as Jira SSL verify setting. If omitted, it inherits `jira.ssl_verify`.
- `prompts.dir`: directory containing editable Jinja2 prompt templates.
- `prompts.*`: file names for each prompt role (individual/executive/ticket-worklog, system/user).
- `report.output_dir`: base output directory. Each run writes to `output_dir/<run_id>/`.
- `report.sqlite_db_path`: SQLite database path for run metadata and Jira API response rows.
- `report.reuse_weekly_jira_snapshots`: when `true` (default), reuse week-scoped Jira snapshots and avoid repeated Jira API calls for already captured weeks.
- `databricks.enabled`: when `true`, writes run metadata and API logs to Databricks SQL tables.
- `databricks.host`, `databricks.http_path`, `databricks.token`: Databricks SQL connection settings.
- `databricks.catalog`, `databricks.schema`: target Unity Catalog location for tables.
- `databricks.runs_table`, `databricks.api_logs_table`: optional table names (defaults provided).
- `debug.log_api_responses`: prints Jira/LLM API response JSON to console (default `true`, truncated).
- Secrets can come from env vars via `${ENV_VAR}` syntax. The app auto-loads `.env` before parsing `config.yaml`.

## Prompt templating with Jinja2

All LLM prompts are externalized under `prompts/` as `.j2` templates.

- Variables are referenced as `{{ variable_name }}`.
- Missing variables fail fast (strict mode) with a clear config/rendering error.
- You can safely tune prompt wording without changing Python code.

Examples:

- `{{ member_name }}`
- `{{ word_count }}`
- `{{ ticket_data }}`

If you add new placeholders to a template, ensure the corresponding context is provided in code.

Metric charts in Markdown are rendered as linked PNG images with chart titles and axis labels.
At the end of the report, an `Appendix` section includes a per-member table of Jira IDs, titles, and summaries.
An additional bottom table includes: person, ticket id, title, description, 200-word worklog summary, status, and LLM-extracted theme.

## Run

```bash
python -m weekly_summary --config config.yaml --start-date 2026-03-30 --end-date 2026-04-05
```

To force a fresh Jira download (ignore cached weekly snapshot) and create a new summary run:

```bash
python -m weekly_summary --config config.yaml --start-date 2026-03-30 --end-date 2026-04-05 --force-jira-repull
```

Optional custom env file:

```bash
python -m weekly_summary --config config.yaml --env-file .env --start-date 2026-03-30 --end-date 2026-04-05
```

If date args are omitted, app uses `report.default_lookback_days`.

Effective weekly snapshot dates are normalized to Monday-Friday using the provided `--start-date` week.

When a prior-week snapshot exists, the report includes a **Week-over-Week Status Changes** section with:

- Transition counts (for example, `In Progress -> Done`)
- Tickets moved to `Done` this week
- Full list of changed statuses
- Current-week tickets that are currently `Done`

Each run gets a unique `run_id`, and artifacts are never overwritten.

## Alembic migrations (Databricks-compatible DDL)

This repo now includes Alembic migration scaffolding under `alembic/`.

Set `DATABASE_URL` to a Databricks SQLAlchemy URL, then run migration with catalog/schema overrides:

```bash
alembic -x catalog=qua_apps -x schema=process-improvements upgrade head
```

Or use the helper script that sources `.env` and runs Alembic for you:

```bash
bash scripts/run_alembic_migrations.sh --catalog qua_apps --schema process-improvements
```

Script behavior:

- Sources env vars from `.env` (or `--env-file <path>`)
- Uses `DATABASE_URL` if present
- Otherwise builds `DATABASE_URL` from `DATABRICKS_HOST`, `DATABRICKS_HTTP_PATH`, `DATABRICKS_TOKEN`
- Supports `--revision <rev>` (default `head`)

Notes:

- Use backtick-escaped identifiers in SQL for names that include `-` (the migration already does this).
- The migration creates Delta tables:
  - `weekly_summary_runs`
  - `weekly_summary_api_logs`
  - `weekly_summary_issue_snapshots`
  - `weekly_summary_person_issue_worklogs`
  - `weekly_summary_issue_changes`
  - `weekly_summary_metrics`

## Web UI (run history + table previews + selective regeneration)

Start the local browser UI:

```bash
python -m weekly_summary.web --config config.yaml --port 8000
```

Then open `http://127.0.0.1:8000`.

Features:

- Browse all runs from SQLite (`runs` table)
- View Jira API responses for a run from SQLite (`jira_api_responses` table)
- Preview rendered Markdown report for that run in-browser
- Browse SQLite and Databricks tables from `/data-tables` with in-app previews
- Regenerate prompt-driven report sections for a selected run after editing prompt templates

From run detail, use **Prompt Sections** to edit templates and selectively regenerate:

- Executive Summary (`executive_system`, `executive_user`)
- Individual Weekly Summaries (`individual_system`, `individual_user`)
- Detailed Ticket Worklog Table (`ticket_worklog_system`, `ticket_worklog_user`)

When a section is regenerated, the run JSON and Markdown artifacts are updated in place.

From run detail, use **Download Outlook Email (.eml)** for an Outlook-friendly email export with inline chart images.

Supported `report.email_sections` values:

- `executive_summary`
- `metrics`
- `status_changes`
- `strategic_initiatives`
- `individual_summaries`
- `appendix`
- `detailed_ticket_worklog`

- `http://127.0.0.1:8000/weekly-summary` → weekly summary homepage
- `http://127.0.0.1:8000/data-tables` → SQLite + Databricks table browser

Recommended Databricks flow:

1. Create Databricks tables via Alembic migration.
2. Enable `databricks.enabled=true` in `config.yaml`.
3. Use the local weekly-summary web app for run previews, Databricks table previews, and selective section regeneration.

## Important Jira caveat

This implementation defines "worked" as **having worklog entries** in the date range.
That is usually cleaner than "updated" but requires your team to log work.
If your workflow doesn't use worklogs consistently, adjust JQL logic accordingly.

## Jira On-Prem (v9.4.5) notes

- Default sample config is aligned to Jira Server/Data Center patterns.
- Worklog user identity matching supports `accountId`, `key`, or `name` from Jira responses.
- If PAT auth is enabled in your instance, use `auth_mode: bearer`; otherwise use `basic`.

## Jira endpoints used

The app calls the following Jira REST endpoints (with `jira.rest_api_version`, default `2`):

- `GET /rest/api/{version}/search`
  - Purpose: find issues matching worklog-based JQL and fetch selected fields.
- `GET /rest/api/{version}/issue/{issueKey}/worklog`
  - Purpose: fetch worklog entries for each issue and map work to configured team members.

## API keys and security

## SSL troubleshooting (self-signed cert chain)

If you get `CERTIFICATE_VERIFY_FAILED` against Jira on-prem:

1. Preferred: export/import your enterprise root CA and set:
   - `jira.ssl_verify: "C:/path/to/enterprise-ca-bundle.pem"`
2. Temporary fallback for testing only:
   - `jira.ssl_verify: false`

Avoid leaving SSL verification disabled in production.

Do not commit `config.yaml` with plaintext API tokens. Prefer environment variables:

- `JIRA_API_TOKEN`
- `OPENAI_API_KEY`
- `DATABRICKS_HOST`
- `DATABRICKS_HTTP_PATH`
- `DATABRICKS_TOKEN`
