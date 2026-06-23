import tempfile
import unittest
from pathlib import Path

from weekly_summary.storage import (
    create_run_id,
    get_jira_api_responses,
    get_jira_weekly_snapshot,
    get_run,
    insert_jira_api_logs,
    insert_run,
    upsert_jira_weekly_snapshot,
)


class StorageTests(unittest.TestCase):
    def test_insert_run_and_jira_rows(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            db_path = Path(temp_dir) / "runs.db"
            run_id = create_run_id()
            output_dir = Path(temp_dir) / run_id
            output_dir.mkdir(parents=True, exist_ok=True)

            insert_run(
                db_path,
                {
                    "run_id": run_id,
                    "created_at": "2026-04-10T12:00:00",
                    "output_dir": str(output_dir),
                    "start_date": "2026-04-01",
                    "end_date": "2026-04-07",
                    "json_path": str(output_dir / "weekly_summary.json"),
                    "markdown_path": str(output_dir / "weekly_summary.md"),
                    "total_issues": "2",
                },
            )

            inserted = insert_jira_api_logs(
                db_path,
                run_id,
                [
                    {
                        "timestamp": "2026-04-10T12:00:01",
                        "source": "jira",
                        "prefix": "Jira GET /rest/api/2/search status=200",
                        "payload": '{"issues": []}',
                    },
                    {
                        "timestamp": "2026-04-10T12:00:02",
                        "source": "llm",
                        "prefix": "LLM chat completion (individual) status=200",
                        "payload": '{}',
                    },
                ],
            )

            self.assertEqual(inserted, 1)
            run = get_run(db_path, run_id)
            self.assertIsNotNone(run)
            self.assertEqual(run["run_id"], run_id)

            jira_rows = get_jira_api_responses(db_path, run_id)
            self.assertEqual(len(jira_rows), 1)
            self.assertEqual(jira_rows[0]["method"], "GET")
            self.assertEqual(jira_rows[0]["endpoint"], "/rest/api/2/search")
            self.assertEqual(jira_rows[0]["status_code"], 200)

    def test_upsert_and_get_weekly_snapshot(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            db_path = Path(temp_dir) / "runs.db"

            upsert_jira_weekly_snapshot(
                db_path=db_path,
                effective_start_date="2026-04-06",
                effective_end_date="2026-04-10",
                jql='worklogDate >= "2026-04-06" AND worklogDate <= "2026-04-10"',
                fields=["summary", "status"],
                issues=[{"key": "ENG-1", "fields": {"summary": "Task"}}],
                worklogs_by_issue={"ENG-1": [{"started": "2026-04-07T12:00:00.000+0000"}]},
                source_run_id="run_1",
            )

            snapshot = get_jira_weekly_snapshot(db_path, "2026-04-06", "2026-04-10")
            self.assertIsNotNone(snapshot)
            self.assertEqual(snapshot["effective_start_date"], "2026-04-06")
            self.assertEqual(snapshot["effective_end_date"], "2026-04-10")
            self.assertEqual(snapshot["source_run_id"], "run_1")
            self.assertEqual(snapshot["issues"][0]["key"], "ENG-1")

            upsert_jira_weekly_snapshot(
                db_path=db_path,
                effective_start_date="2026-04-06",
                effective_end_date="2026-04-10",
                jql='worklogDate >= "2026-04-06" AND worklogDate <= "2026-04-10"',
                fields=["summary"],
                issues=[{"key": "ENG-2", "fields": {"summary": "Updated Task"}}],
                worklogs_by_issue={"ENG-2": []},
                source_run_id="run_2",
            )

            updated = get_jira_weekly_snapshot(db_path, "2026-04-06", "2026-04-10")
            self.assertIsNotNone(updated)
            self.assertEqual(updated["source_run_id"], "run_2")
            self.assertEqual(updated["issues"][0]["key"], "ENG-2")


if __name__ == "__main__":
    unittest.main()
