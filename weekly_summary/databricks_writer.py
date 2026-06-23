import json
import re
from typing import Any, Dict, Iterable, List

from .exceptions import ConfigError

JIRA_PREFIX_RE = re.compile(r"^Jira\s+(?P<method>\w+)\s+(?P<endpoint>\S+)\s+status=(?P<status>\d+)")
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _quoted_identifier(identifier: str) -> str:
    return f"`{identifier.replace('`', '``')}`"


def _validate_identifier(value: str, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ConfigError(f"databricks.{field_name} must be set when databricks.enabled=true")
    if not IDENTIFIER_RE.match(text):
        raise ConfigError(
            f"databricks.{field_name} must contain only letters, numbers, underscores, or hyphens"
        )
    return text


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("'", "''")
    return f"'{text}'"


def _qualify_table(catalog: str, schema: str, table: str) -> str:
    return ".".join((_quoted_identifier(catalog), _quoted_identifier(schema), _quoted_identifier(table)))


def _run_row(
    report: Dict[str, Any],
    run_id: str,
    created_at: str,
    output_dir: str,
    json_path: str,
    markdown_path: str,
) -> Dict[str, Any]:
    return {
        "run_id": run_id,
        "generated_at": created_at,
        "start_date": report.get("date_range", {}).get("start"),
        "end_date": report.get("date_range", {}).get("end"),
        "total_issues": int(report.get("total_issues", 0)),
        "output_dir": output_dir,
        "json_path": json_path,
        "markdown_path": markdown_path,
        "report_json": json.dumps(report, ensure_ascii=False),
    }


def _api_log_rows(run_id: str, api_logs: Iterable[Dict[str, str]]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for row in api_logs:
        method = None
        endpoint = None
        status_code = None
        prefix = row.get("prefix", "")
        if row.get("source") == "jira":
            match = JIRA_PREFIX_RE.match(prefix)
            if match:
                method = match.group("method")
                endpoint = match.group("endpoint")
                status_code = int(match.group("status"))

        rows.append(
            {
                "run_id": run_id,
                "timestamp": row.get("timestamp"),
                "source": row.get("source"),
                "method": method,
                "endpoint": endpoint,
                "status_code": status_code,
                "prefix": prefix,
                "payload": row.get("payload"),
            }
        )
    return rows


def write_run_to_databricks(
    databricks_cfg: Dict[str, Any],
    report: Dict[str, Any],
    run_id: str,
    created_at: str,
    output_dir: str,
    json_path: str,
    markdown_path: str,
    api_logs: Iterable[Dict[str, str]],
) -> Dict[str, int]:
    try:
        from databricks import sql
    except ImportError as exc:
        raise ConfigError(
            "databricks-sql-connector is required when databricks.enabled=true. Install dependencies from requirements.txt"
        ) from exc

    host = str(databricks_cfg.get("host", "")).strip()
    token = str(databricks_cfg.get("token", "")).strip()
    http_path = str(databricks_cfg.get("http_path", "")).strip()
    catalog = _validate_identifier(databricks_cfg.get("catalog", ""), "catalog")
    schema = _validate_identifier(databricks_cfg.get("schema", ""), "schema")
    runs_table = _validate_identifier(databricks_cfg.get("runs_table", "weekly_summary_runs"), "runs_table")
    api_logs_table = _validate_identifier(databricks_cfg.get("api_logs_table", "weekly_summary_api_logs"), "api_logs_table")

    if not host:
        raise ConfigError("databricks.host must be set when databricks.enabled=true")
    if not token:
        raise ConfigError("databricks.token must be set when databricks.enabled=true")
    if not http_path:
        raise ConfigError("databricks.http_path must be set when databricks.enabled=true")

    run_row = _run_row(report, run_id, created_at, output_dir, json_path, markdown_path)
    log_rows = _api_log_rows(run_id, api_logs)

    runs_table_qualified = _qualify_table(catalog, schema, runs_table)
    api_logs_table_qualified = _qualify_table(catalog, schema, api_logs_table)

    with sql.connect(server_hostname=host, http_path=http_path, access_token=token) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {_quoted_identifier(catalog)}.{_quoted_identifier(schema)}")
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {runs_table_qualified} (
                    run_id STRING,
                    generated_at STRING,
                    start_date STRING,
                    end_date STRING,
                    total_issues INT,
                    output_dir STRING,
                    json_path STRING,
                    markdown_path STRING,
                    report_json STRING
                )
                """
            )
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {api_logs_table_qualified} (
                    run_id STRING,
                    timestamp STRING,
                    source STRING,
                    method STRING,
                    endpoint STRING,
                    status_code INT,
                    prefix STRING,
                    payload STRING
                )
                """
            )

            cursor.execute(
                "INSERT INTO "
                + runs_table_qualified
                + " (run_id, generated_at, start_date, end_date, total_issues, output_dir, json_path, markdown_path, report_json)"
                + " VALUES ("
                + ", ".join(
                    [
                        _sql_literal(run_row["run_id"]),
                        _sql_literal(run_row["generated_at"]),
                        _sql_literal(run_row["start_date"]),
                        _sql_literal(run_row["end_date"]),
                        _sql_literal(run_row["total_issues"]),
                        _sql_literal(run_row["output_dir"]),
                        _sql_literal(run_row["json_path"]),
                        _sql_literal(run_row["markdown_path"]),
                        _sql_literal(run_row["report_json"]),
                    ]
                )
                + ")"
            )

            if log_rows:
                value_chunks = []
                for row in log_rows:
                    value_chunks.append(
                        "(" + ", ".join(
                            [
                                _sql_literal(row["run_id"]),
                                _sql_literal(row["timestamp"]),
                                _sql_literal(row["source"]),
                                _sql_literal(row["method"]),
                                _sql_literal(row["endpoint"]),
                                _sql_literal(row["status_code"]),
                                _sql_literal(row["prefix"]),
                                _sql_literal(row["payload"]),
                            ]
                        ) + ")"
                    )
                cursor.execute(
                    "INSERT INTO "
                    + api_logs_table_qualified
                    + " (run_id, timestamp, source, method, endpoint, status_code, prefix, payload)"
                    + " VALUES "
                    + ",".join(value_chunks)
                )

        # Be explicit about persistence even if connector/runtime defaults differ.
        connection.commit()

    return {"runs_inserted": 1, "api_logs_inserted": len(log_rows)}
