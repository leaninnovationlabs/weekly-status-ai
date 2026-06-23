"""Create Databricks-compatible weekly summary analytics tables.

Revision ID: 20260413_01
Revises:
Create Date: 2026-04-13 14:55:00
"""

from __future__ import annotations

from alembic import context
from alembic import op

# revision identifiers, used by Alembic.
revision = "20260413_01"
down_revision = None
branch_labels = None
depends_on = None


def _qualified_schema() -> str:
    x_args = context.get_x_argument(as_dictionary=True)
    catalog = (x_args.get("catalog") or "main").strip()
    schema = (x_args.get("schema") or "default").strip()
    return f"`{catalog}`.`{schema}`"


def _is_sqlite() -> bool:
    bind = op.get_bind()
    return bool(bind is not None and bind.dialect.name == "sqlite")


def _ddl_create_runs_table(qualified_schema: str) -> str:
    return f"""
    CREATE TABLE IF NOT EXISTS {qualified_schema}.`weekly_summary_runs` (
      run_sk BIGINT GENERATED ALWAYS AS IDENTITY,
      run_id STRING NOT NULL,
      generated_at STRING,
      start_date STRING,
      end_date STRING,
      total_issues INT,
      output_dir STRING,
      json_path STRING,
      markdown_path STRING,
      report_json STRING
    )
    USING DELTA
    """


def _sqlite_upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS weekly_summary_runs (
          run_sk INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL,
          generated_at TEXT,
          start_date TEXT,
          end_date TEXT,
          total_issues INTEGER,
          output_dir TEXT,
          json_path TEXT,
          markdown_path TEXT,
          report_json TEXT
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS weekly_summary_api_logs (
          api_log_sk INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL,
          timestamp TEXT,
          source TEXT NOT NULL,
          method TEXT,
          endpoint TEXT,
          status_code INTEGER,
          prefix TEXT NOT NULL,
          payload TEXT
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS weekly_summary_issue_snapshots (
          issue_snapshot_sk INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL,
          week_start_date TEXT NOT NULL,
          week_end_date TEXT NOT NULL,
          issue_key TEXT NOT NULL,
          issue_summary TEXT,
          issue_type TEXT,
          project_key TEXT,
          status_name TEXT,
          status_category TEXT,
          priority_name TEXT,
          assignee_jira_user_id TEXT,
          assignee_display_name TEXT,
          reporter_jira_user_id TEXT,
          reporter_display_name TEXT,
          reporter_is_internal INTEGER,
          creator_jira_user_id TEXT,
          creator_display_name TEXT,
          creator_is_internal INTEGER,
          epic_key TEXT,
          parent_issue_key TEXT,
          labels_json TEXT,
          story_points REAL,
          issue_created_at TEXT,
          issue_updated_at TEXT,
          issue_resolved_at TEXT,
          created_at TEXT NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS weekly_summary_person_issue_worklogs (
          person_issue_worklog_sk INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL,
          week_start_date TEXT NOT NULL,
          week_end_date TEXT NOT NULL,
          person_jira_user_id TEXT NOT NULL,
          person_display_name TEXT,
          person_is_internal INTEGER,
          issue_key TEXT NOT NULL,
          issue_summary TEXT,
          worklog_seconds INTEGER NOT NULL,
          worklog_entry_count INTEGER NOT NULL,
          worklog_first_at TEXT,
          worklog_last_at TEXT,
          summary_word_limit INTEGER NOT NULL,
          worklog_summary TEXT,
          ticket_theme TEXT,
          created_at TEXT NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS weekly_summary_issue_changes (
          issue_change_sk INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL,
          prior_run_id TEXT,
          week_start_date TEXT NOT NULL,
          week_end_date TEXT NOT NULL,
          issue_key TEXT NOT NULL,
          change_detected INTEGER NOT NULL,
          status_changed INTEGER NOT NULL,
          old_status_name TEXT,
          new_status_name TEXT,
          assignee_changed INTEGER NOT NULL,
          old_assignee_jira_user_id TEXT,
          new_assignee_jira_user_id TEXT,
          priority_changed INTEGER NOT NULL,
          old_priority_name TEXT,
          new_priority_name TEXT,
          resolution_changed INTEGER NOT NULL,
          old_resolved_at TEXT,
          new_resolved_at TEXT,
          creator_origin_changed INTEGER NOT NULL,
          old_creator_is_internal INTEGER,
          new_creator_is_internal INTEGER,
          changed_fields_json TEXT,
          created_at TEXT NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS weekly_summary_metrics (
          metric_sk INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL,
          week_start_date TEXT NOT NULL,
          week_end_date TEXT NOT NULL,
          metric_scope TEXT NOT NULL,
          metric_name TEXT NOT NULL,
          person_jira_user_id TEXT,
          person_display_name TEXT,
          metric_value REAL NOT NULL,
          creator_is_internal INTEGER,
          reporter_is_internal INTEGER,
          created_by_internal_count INTEGER,
          created_by_external_count INTEGER,
          worked_internal_created_count INTEGER,
          worked_external_created_count INTEGER,
          issue_type TEXT,
          project_key TEXT,
          created_at TEXT NOT NULL
        )
        """
    )


def _sqlite_downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS weekly_summary_metrics")
    op.execute("DROP TABLE IF EXISTS weekly_summary_issue_changes")
    op.execute("DROP TABLE IF EXISTS weekly_summary_person_issue_worklogs")
    op.execute("DROP TABLE IF EXISTS weekly_summary_issue_snapshots")
    op.execute("DROP TABLE IF EXISTS weekly_summary_api_logs")
    op.execute("DROP TABLE IF EXISTS weekly_summary_runs")


def _ddl_create_api_logs_table(qualified_schema: str) -> str:
    return f"""
    CREATE TABLE IF NOT EXISTS {qualified_schema}.`weekly_summary_api_logs` (
      api_log_sk BIGINT GENERATED ALWAYS AS IDENTITY,
      run_id STRING NOT NULL,
      timestamp STRING,
      source STRING NOT NULL,
      method STRING,
      endpoint STRING,
      status_code INT,
      prefix STRING NOT NULL,
      payload STRING
    )
    USING DELTA
    """


def _ddl_create_issue_snapshots_table(qualified_schema: str) -> str:
    return f"""
    CREATE TABLE IF NOT EXISTS {qualified_schema}.`weekly_summary_issue_snapshots` (
      issue_snapshot_sk BIGINT GENERATED ALWAYS AS IDENTITY,
      run_id STRING NOT NULL,
      week_start_date DATE NOT NULL,
      week_end_date DATE NOT NULL,
      issue_key STRING NOT NULL,
      issue_summary STRING,
      issue_type STRING,
      project_key STRING,
      status_name STRING,
      status_category STRING,
      priority_name STRING,
      assignee_jira_user_id STRING,
      assignee_display_name STRING,
      reporter_jira_user_id STRING,
      reporter_display_name STRING,
      reporter_is_internal BOOLEAN,
      creator_jira_user_id STRING,
      creator_display_name STRING,
      creator_is_internal BOOLEAN,
      epic_key STRING,
      parent_issue_key STRING,
      labels ARRAY<STRING>,
      story_points DOUBLE,
      issue_created_at TIMESTAMP,
      issue_updated_at TIMESTAMP,
      issue_resolved_at TIMESTAMP,
      created_at TIMESTAMP NOT NULL
    )
    USING DELTA
    """


def _ddl_create_person_issue_worklogs_table(qualified_schema: str) -> str:
    return f"""
    CREATE TABLE IF NOT EXISTS {qualified_schema}.`weekly_summary_person_issue_worklogs` (
      person_issue_worklog_sk BIGINT GENERATED ALWAYS AS IDENTITY,
      run_id STRING NOT NULL,
      week_start_date DATE NOT NULL,
      week_end_date DATE NOT NULL,
      person_jira_user_id STRING NOT NULL,
      person_display_name STRING,
      person_is_internal BOOLEAN,
      issue_key STRING NOT NULL,
      issue_summary STRING,
      worklog_seconds BIGINT NOT NULL,
      worklog_entry_count INT NOT NULL,
      worklog_first_at TIMESTAMP,
      worklog_last_at TIMESTAMP,
      summary_word_limit INT NOT NULL,
      worklog_summary STRING,
      ticket_theme STRING,
      created_at TIMESTAMP NOT NULL
    )
    USING DELTA
    """


def _ddl_create_issue_changes_table(qualified_schema: str) -> str:
    return f"""
    CREATE TABLE IF NOT EXISTS {qualified_schema}.`weekly_summary_issue_changes` (
      issue_change_sk BIGINT GENERATED ALWAYS AS IDENTITY,
      run_id STRING NOT NULL,
      prior_run_id STRING,
      week_start_date DATE NOT NULL,
      week_end_date DATE NOT NULL,
      issue_key STRING NOT NULL,
      change_detected BOOLEAN NOT NULL,
      status_changed BOOLEAN NOT NULL,
      old_status_name STRING,
      new_status_name STRING,
      assignee_changed BOOLEAN NOT NULL,
      old_assignee_jira_user_id STRING,
      new_assignee_jira_user_id STRING,
      priority_changed BOOLEAN NOT NULL,
      old_priority_name STRING,
      new_priority_name STRING,
      resolution_changed BOOLEAN NOT NULL,
      old_resolved_at TIMESTAMP,
      new_resolved_at TIMESTAMP,
      creator_origin_changed BOOLEAN NOT NULL,
      old_creator_is_internal BOOLEAN,
      new_creator_is_internal BOOLEAN,
      changed_fields_json STRING,
      created_at TIMESTAMP NOT NULL
    )
    USING DELTA
    """


def _ddl_create_metrics_table(qualified_schema: str) -> str:
    return f"""
    CREATE TABLE IF NOT EXISTS {qualified_schema}.`weekly_summary_metrics` (
      metric_sk BIGINT GENERATED ALWAYS AS IDENTITY,
      run_id STRING NOT NULL,
      week_start_date DATE NOT NULL,
      week_end_date DATE NOT NULL,
      metric_scope STRING NOT NULL,
      metric_name STRING NOT NULL,
      person_jira_user_id STRING,
      person_display_name STRING,
      metric_value DOUBLE NOT NULL,
      creator_is_internal BOOLEAN,
      reporter_is_internal BOOLEAN,
      created_by_internal_count BIGINT,
      created_by_external_count BIGINT,
      worked_internal_created_count BIGINT,
      worked_external_created_count BIGINT,
      issue_type STRING,
      project_key STRING,
      created_at TIMESTAMP NOT NULL
    )
    USING DELTA
    """


def upgrade() -> None:
    if _is_sqlite():
        _sqlite_upgrade()
        return

    qualified_schema = _qualified_schema()

    op.execute(f"CREATE SCHEMA IF NOT EXISTS {qualified_schema}")
    op.execute(_ddl_create_runs_table(qualified_schema))
    op.execute(_ddl_create_api_logs_table(qualified_schema))
    op.execute(_ddl_create_issue_snapshots_table(qualified_schema))
    op.execute(_ddl_create_person_issue_worklogs_table(qualified_schema))
    op.execute(_ddl_create_issue_changes_table(qualified_schema))
    op.execute(_ddl_create_metrics_table(qualified_schema))


def downgrade() -> None:
    if _is_sqlite():
        _sqlite_downgrade()
        return

    qualified_schema = _qualified_schema()

    op.execute(f"DROP TABLE IF EXISTS {qualified_schema}.`weekly_summary_metrics`")
    op.execute(f"DROP TABLE IF EXISTS {qualified_schema}.`weekly_summary_issue_changes`")
    op.execute(f"DROP TABLE IF EXISTS {qualified_schema}.`weekly_summary_person_issue_worklogs`")
    op.execute(f"DROP TABLE IF EXISTS {qualified_schema}.`weekly_summary_issue_snapshots`")
    op.execute(f"DROP TABLE IF EXISTS {qualified_schema}.`weekly_summary_api_logs`")
    op.execute(f"DROP TABLE IF EXISTS {qualified_schema}.`weekly_summary_runs`")
