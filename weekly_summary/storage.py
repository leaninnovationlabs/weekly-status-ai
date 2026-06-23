import datetime as dt
import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

JIRA_PREFIX_RE = re.compile(r"^Jira\s+(?P<method>\w+)\s+(?P<endpoint>\S+)\s+status=(?P<status>\d+)")


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def create_run_id() -> str:
    timestamp = _utc_now().strftime("%Y%m%d_%H%M%S")
    suffix = uuid.uuid4().hex[:6]
    return f"run_{timestamp}_{suffix}"


def ensure_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                output_dir TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                json_path TEXT NOT NULL,
                markdown_path TEXT NOT NULL,
                total_issues INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jira_weekly_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                effective_start_date TEXT NOT NULL,
                effective_end_date TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                source_run_id TEXT,
                jql TEXT NOT NULL,
                fields_json TEXT NOT NULL,
                issues_json TEXT NOT NULL,
                worklogs_json TEXT NOT NULL,
                UNIQUE(effective_start_date, effective_end_date)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jira_api_responses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                method TEXT,
                endpoint TEXT,
                status_code INTEGER,
                prefix TEXT NOT NULL,
                payload TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES runs(run_id)
            )
            """
        )


def insert_run(db_path: Path, run_row: Dict[str, str]) -> None:
    ensure_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO runs (run_id, created_at, output_dir, start_date, end_date, json_path, markdown_path, total_issues)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_row["run_id"],
                run_row["created_at"],
                run_row["output_dir"],
                run_row["start_date"],
                run_row["end_date"],
                run_row["json_path"],
                run_row["markdown_path"],
                int(run_row["total_issues"]),
            ),
        )


def insert_jira_api_logs(db_path: Path, run_id: str, rows: Iterable[Dict[str, str]]) -> int:
    ensure_db(db_path)
    inserted = 0
    with sqlite3.connect(str(db_path)) as conn:
        for row in rows:
            if row.get("source") != "jira":
                continue
            method = None
            endpoint = None
            status_code = None
            match = JIRA_PREFIX_RE.match(row.get("prefix", ""))
            if match:
                method = match.group("method")
                endpoint = match.group("endpoint")
                status_code = int(match.group("status"))

            conn.execute(
                """
                INSERT INTO jira_api_responses (run_id, timestamp, method, endpoint, status_code, prefix, payload)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    row.get("timestamp", _utc_now().isoformat()),
                    method,
                    endpoint,
                    status_code,
                    row.get("prefix", ""),
                    row.get("payload", ""),
                ),
            )
            inserted += 1
    return inserted


def upsert_jira_weekly_snapshot(
    db_path: Path,
    effective_start_date: str,
    effective_end_date: str,
    jql: str,
    fields: List[str],
    issues: List[Dict[str, Any]],
    worklogs_by_issue: Dict[str, List[Dict[str, Any]]],
    source_run_id: Optional[str] = None,
) -> None:
    ensure_db(db_path)
    captured_at = _utc_now().isoformat()
    fields_json = json.dumps(fields, ensure_ascii=False)
    issues_json = json.dumps(issues, ensure_ascii=False)
    worklogs_json = json.dumps(worklogs_by_issue, ensure_ascii=False)
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO jira_weekly_snapshots (
                effective_start_date,
                effective_end_date,
                captured_at,
                source_run_id,
                jql,
                fields_json,
                issues_json,
                worklogs_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(effective_start_date, effective_end_date)
            DO UPDATE SET
                captured_at = excluded.captured_at,
                source_run_id = excluded.source_run_id,
                jql = excluded.jql,
                fields_json = excluded.fields_json,
                issues_json = excluded.issues_json,
                worklogs_json = excluded.worklogs_json
            """,
            (
                effective_start_date,
                effective_end_date,
                captured_at,
                source_run_id,
                jql,
                fields_json,
                issues_json,
                worklogs_json,
            ),
        )


def get_jira_weekly_snapshot(db_path: Path, effective_start_date: str, effective_end_date: str) -> Optional[Dict[str, Any]]:
    ensure_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            """
            SELECT effective_start_date, effective_end_date, captured_at, source_run_id, jql, fields_json, issues_json, worklogs_json
            FROM jira_weekly_snapshots
            WHERE effective_start_date = ? AND effective_end_date = ?
            """,
            (effective_start_date, effective_end_date),
        ).fetchone()
        if not row:
            return None
        return {
            "effective_start_date": row["effective_start_date"],
            "effective_end_date": row["effective_end_date"],
            "captured_at": row["captured_at"],
            "source_run_id": row["source_run_id"],
            "jql": row["jql"],
            "fields": json.loads(row["fields_json"]),
            "issues": json.loads(row["issues_json"]),
            "worklogs_by_issue": json.loads(row["worklogs_json"]),
        }


def list_runs(db_path: Path) -> List[Dict[str, str]]:
    ensure_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT run_id, created_at, output_dir, start_date, end_date, markdown_path, total_issues FROM runs ORDER BY created_at DESC"
        ).fetchall()
        return [dict(row) for row in rows]


def get_run(db_path: Path, run_id: str):
    ensure_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT run_id, created_at, output_dir, start_date, end_date, json_path, markdown_path, total_issues FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        return dict(row) if row else None


def get_jira_api_responses(db_path: Path, run_id: str) -> List[Dict[str, str]]:
    ensure_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT id, timestamp, method, endpoint, status_code, prefix, payload
            FROM jira_api_responses
            WHERE run_id = ?
            ORDER BY id ASC
            """,
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]
