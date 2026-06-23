import datetime as dt
import argparse
from pathlib import Path
from zoneinfo import ZoneInfo

from .api_logging import clear_api_logs, get_api_logs
from .config import load_config, load_dotenv_file
from .databricks_writer import write_run_to_databricks
from .exceptions import ConfigError
from .output import create_run_output_dir, write_outputs
from .report_builder import build_report, fetch_jira_dataset
from .storage import (
    create_run_id,
    get_jira_weekly_snapshot,
    insert_jira_api_logs,
    insert_run,
    upsert_jira_weekly_snapshot,
)
from .utils import default_date_range, effective_workweek, parse_date

EASTERN_TZ = ZoneInfo("America/New_York")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Jira weekly team summary and metrics.")
    parser.add_argument("--config", default="config.yaml", help="Path to config YAML")
    parser.add_argument("--env-file", default=".env", help="Path to .env file for secrets")
    parser.add_argument("--start-date", help="Start date YYYY-MM-DD")
    parser.add_argument("--end-date", help="End date YYYY-MM-DD")
    parser.add_argument(
        "--force-jira-repull",
        action="store_true",
        help="Ignore cached weekly Jira snapshot and fetch fresh Jira data for this run.",
    )
    args = parser.parse_args()

    load_dotenv_file(args.env_file)
    config = load_config(args.config)
    report_cfg = config.get("report", {})
    clear_api_logs()

    start = parse_date(args.start_date)
    end = parse_date(args.end_date)
    explicit_date_range = bool(args.start_date and args.end_date)

    if not start or not end:
        default_start, default_end = default_date_range(int(report_cfg.get("default_lookback_days", 7)))
        start = start or default_start
        end = end or default_end

    if start > end:
        raise ConfigError("start date cannot be after end date")

    if explicit_date_range:
        effective_start, effective_end = start, end
    else:
        effective_start, effective_end = effective_workweek(start)

    base_output_dir = Path(report_cfg.get("output_dir", "./output"))
    db_path = Path(report_cfg.get("sqlite_db_path", str(base_output_dir / "runs.db")))
    snapshot_storage_enabled = bool(report_cfg.get("reuse_weekly_jira_snapshots", True))
    reuse_weekly_snapshots = snapshot_storage_enabled and not args.force_jira_repull
    prior_effective_start, prior_effective_end = effective_workweek(effective_start - dt.timedelta(days=7))
    prior_jira_data = get_jira_weekly_snapshot(
        db_path,
        prior_effective_start.isoformat(),
        prior_effective_end.isoformat(),
    )

    jira_data = None
    cached_snapshot = None
    if reuse_weekly_snapshots:
        cached_snapshot = get_jira_weekly_snapshot(db_path, effective_start.isoformat(), effective_end.isoformat())
    if cached_snapshot:
        jira_data = {
            "jql": cached_snapshot.get("jql", ""),
            "fields": cached_snapshot.get("fields", []),
            "issues": cached_snapshot.get("issues", []),
            "worklogs_by_issue": cached_snapshot.get("worklogs_by_issue", {}),
        }
        print(
            "Reusing Jira snapshot for effective week "
            f"{effective_start.isoformat()} to {effective_end.isoformat()} "
            f"(captured_at={cached_snapshot.get('captured_at')})."
        )
    else:
        jira_data = fetch_jira_dataset(config, effective_start, effective_end)
        if snapshot_storage_enabled:
            upsert_jira_weekly_snapshot(
                db_path=db_path,
                effective_start_date=effective_start.isoformat(),
                effective_end_date=effective_end.isoformat(),
                jql=jira_data.get("jql", ""),
                fields=jira_data.get("fields", []),
                issues=jira_data.get("issues", []),
                worklogs_by_issue=jira_data.get("worklogs_by_issue", {}),
            )
            print(
                "Captured Jira snapshot for effective week "
                f"{effective_start.isoformat()} to {effective_end.isoformat()}."
            )

    report = build_report(
        config,
        effective_start,
        effective_end,
        jira_data=jira_data,
        prior_jira_data=prior_jira_data,
    )
    run_id = create_run_id()
    created_at = dt.datetime.now(EASTERN_TZ).isoformat()
    output_dir = create_run_output_dir(base_output_dir, run_id)
    api_logs = get_api_logs()
    json_path, md_path, jira_csv_path, llm_csv_path = write_outputs(report, output_dir, api_logs=api_logs)

    insert_run(
        db_path,
        {
            "run_id": run_id,
            "created_at": created_at,
            "output_dir": str(output_dir),
            "start_date": report["date_range"]["start"],
            "end_date": report["date_range"]["end"],
            "json_path": str(json_path),
            "markdown_path": str(md_path),
            "total_issues": str(report.get("total_issues", 0)),
        },
    )
    jira_rows = insert_jira_api_logs(db_path, run_id, api_logs)
    if not cached_snapshot and snapshot_storage_enabled:
        upsert_jira_weekly_snapshot(
            db_path=db_path,
            effective_start_date=effective_start.isoformat(),
            effective_end_date=effective_end.isoformat(),
            jql=jira_data.get("jql", ""),
            fields=jira_data.get("fields", []),
            issues=jira_data.get("issues", []),
            worklogs_by_issue=jira_data.get("worklogs_by_issue", {}),
            source_run_id=run_id,
        )

    databricks_cfg = config.get("databricks", {})
    databricks_result = None
    if databricks_cfg.get("enabled", False):
        databricks_result = write_run_to_databricks(
            databricks_cfg=databricks_cfg,
            report=report,
            run_id=run_id,
            created_at=created_at,
            output_dir=str(output_dir),
            json_path=str(json_path),
            markdown_path=str(md_path),
            api_logs=api_logs,
        )

    print(f"Run ID: {run_id}")
    print(f"Run output directory: {output_dir}")
    print(f"Generated report JSON: {json_path}")
    print(f"Generated report Markdown: {md_path}")
    print(f"Generated Jira API CSV: {jira_csv_path}")
    print(f"Generated LLM API CSV: {llm_csv_path}")
    print(f"Stored Jira API rows in SQLite: {jira_rows} ({db_path})")
    if databricks_result:
        print(
            "Stored in Databricks: "
            f"runs={databricks_result['runs_inserted']}, "
            f"api_logs={databricks_result['api_logs_inserted']}"
        )


if __name__ == "__main__":
    main()
