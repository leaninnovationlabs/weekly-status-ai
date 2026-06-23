import datetime as dt
import unittest
from unittest.mock import patch

from weekly_summary.report_builder import build_report


class FakeJiraClient:
    def __init__(self, *args, **kwargs):
        pass

    def search_issues(self, jql, fields):
        return [
            {
                "key": "ENG-1",
                "fields": {
                    "summary": "Implement endpoint",
                    "description": "Delivered API changes",
                    "issuetype": {"name": "Task", "subtask": False},
                    "status": {"name": "Done"},
                    "assignee": {"displayName": "Dev A"},
                    "reporter": {"displayName": "Requester A", "accountId": "req-1"},
                    "parent": None,
                    "customfield_10014": "EPIC-1",
                },
            },
            {
                "key": "ENG-2",
                "fields": {
                    "summary": "Internal initiative task",
                    "description": "Internal initiative work",
                    "issuetype": {"name": "Task", "subtask": False},
                    "status": {"name": "In Progress"},
                    "assignee": {"displayName": "Dev A"},
                    "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                    "parent": None,
                    "customfield_10014": "EPIC-1",
                },
            },
            {
                "key": "EPIC-1",
                "fields": {
                    "summary": "Platform modernization",
                    "description": "Epic umbrella",
                    "issuetype": {"name": "Epic", "subtask": False},
                    "status": {"name": "In Progress"},
                    "assignee": {"displayName": "Dev A"},
                    "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                    "parent": None,
                    "customfield_10014": None,
                },
            },
            {
                "key": "ENG-3",
                "fields": {
                    "summary": "Subtask of internal parent",
                    "description": "Subtask",
                    "issuetype": {"name": "Sub-task", "subtask": True},
                    "status": {"name": "Done"},
                    "assignee": {"displayName": "Dev A"},
                    "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                    "parent": {"key": "ENG-4", "fields": {"issuetype": {"name": "Task"}}},
                    "customfield_10014": None,
                },
            },
            {
                "key": "ENG-4",
                "fields": {
                    "summary": "Internal parent task",
                    "description": "Parent issue",
                    "issuetype": {"name": "Task", "subtask": False},
                    "status": {"name": "In Progress"},
                    "assignee": {"displayName": "Dev A"},
                    "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                    "parent": None,
                    "customfield_10014": None,
                },
            },
            {
                "key": "ENG-5",
                "fields": {
                    "summary": "Internal standalone task",
                    "description": "Standalone",
                    "issuetype": {"name": "Task", "subtask": False},
                    "status": {"name": "Done"},
                    "assignee": {"displayName": "Dev A"},
                    "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                    "parent": None,
                    "customfield_10014": None,
                },
            },
        ]

    def get_issue_worklogs(self, issue_key):
        return [
            {
                "author": {"name": "venka.ashtakala", "displayName": "Venka"},
                "started": "2026-04-07T12:00:00.000+0000",
                "timeSpent": "1h",
                "timeSpentSeconds": 3600,
                "comment": "Completed implementation",
            }
        ]


class ReportBuilderTests(unittest.TestCase):
    @patch("weekly_summary.report_builder.JiraClient", FakeJiraClient)
    def test_build_report_without_llm(self):
        config = {
            "jira": {
                "base_url": "https://jira.example.local",
                "auth_mode": "bearer",
                "api_token": "token",
                "team_member_user_ids": ["venka.ashtakala"],
                "team_member_output_order": ["venka.ashtakala"],
                "ignore_issue_keys": [],
                "epic_link_field": "customfield_10014",
            },
            "llm": {"enabled": False},
            "report": {"summary_word_count": 200},
            "debug": {"log_api_responses": False},
            "prompts": {"dir": "./prompts"},
        }

        prior_jira_data = {
            "effective_start_date": "2026-03-25",
            "effective_end_date": "2026-03-31",
            "issues": [
                {
                    "key": "ENG-1",
                    "fields": {
                        "summary": "Implement endpoint",
                        "description": "Delivered API changes",
                        "issuetype": {"name": "Task", "subtask": False},
                        "status": {"name": "In Progress"},
                        "assignee": {"displayName": "Dev A"},
                        "reporter": {"displayName": "Requester A", "accountId": "req-1"},
                        "parent": None,
                        "customfield_10014": "EPIC-1",
                    },
                },
                {
                    "key": "ENG-2",
                    "fields": {
                        "summary": "Internal initiative task",
                        "description": "Internal initiative work",
                        "issuetype": {"name": "Task", "subtask": False},
                        "status": {"name": "To Do"},
                        "assignee": {"displayName": "Dev A"},
                        "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                        "parent": None,
                        "customfield_10014": "EPIC-1",
                    },
                },
                {
                    "key": "EPIC-1",
                    "fields": {
                        "summary": "Platform modernization",
                        "description": "Epic umbrella",
                        "issuetype": {"name": "Epic", "subtask": False},
                        "status": {"name": "To Do"},
                        "assignee": {"displayName": "Dev A"},
                        "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                        "parent": None,
                        "customfield_10014": None,
                    },
                },
                {
                    "key": "ENG-3",
                    "fields": {
                        "summary": "Subtask of internal parent",
                        "description": "Subtask",
                        "issuetype": {"name": "Sub-task", "subtask": True},
                        "status": {"name": "Done"},
                        "assignee": {"displayName": "Dev A"},
                        "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                        "parent": {"key": "ENG-4", "fields": {"issuetype": {"name": "Task"}}},
                        "customfield_10014": None,
                    },
                },
                {
                    "key": "ENG-4",
                    "fields": {
                        "summary": "Internal parent task",
                        "description": "Parent issue",
                        "issuetype": {"name": "Task", "subtask": False},
                        "status": {"name": "In Progress"},
                        "assignee": {"displayName": "Dev A"},
                        "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                        "parent": None,
                        "customfield_10014": None,
                    },
                },
                {
                    "key": "ENG-5",
                    "fields": {
                        "summary": "Internal standalone task",
                        "description": "Standalone",
                        "issuetype": {"name": "Task", "subtask": False},
                        "status": {"name": "In Review"},
                        "assignee": {"displayName": "Dev A"},
                        "reporter": {"displayName": "Venka", "accountId": "venka.ashtakala"},
                        "parent": None,
                        "customfield_10014": None,
                    },
                },
            ],
        }

        report = build_report(
            config,
            dt.date(2026, 4, 1),
            dt.date(2026, 4, 10),
            prior_jira_data=prior_jira_data,
        )

        self.assertEqual(report["total_issues"], 6)
        self.assertEqual(report["member_summaries"]["venka.ashtakala"]["ticket_count"], 6)
        self.assertIn("ENG-1", report["member_summaries"]["venka.ashtakala"]["summary"])
        self.assertEqual(report["metrics"]["external_requested_tickets"].get("Requester A"), 1)
        self.assertEqual(report["metrics"]["internal_requested_tickets"].get("Venka"), 5)

        strategic = report["strategic_initiatives"]
        self.assertTrue(any(item["epic_key"] == "EPIC-1" for item in strategic["parent_epics"]))
        self.assertTrue(any(item["parent_key"] == "ENG-4" for item in strategic["parent_issues"]))
        self.assertTrue(any(item["key"] == "ENG-5" for item in strategic["standalone_issues"]))

        status_changes = report["status_changes"]
        self.assertEqual(status_changes["previous_week"]["start"], "2026-03-25")
        self.assertEqual(status_changes["previous_week"]["end"], "2026-03-31")
        self.assertEqual(status_changes["compared_issue_count"], 6)
        self.assertEqual(status_changes["changed_status_count"], 4)
        self.assertEqual(status_changes["moved_to_done_count"], 2)
        self.assertEqual(status_changes["transition_counts"].get("In Progress -> Done"), 1)
        self.assertEqual(status_changes["transition_counts"].get("To Do -> In Progress"), 2)
        self.assertEqual(status_changes["transition_counts"].get("In Review -> Done"), 1)
        self.assertTrue(any(item["key"] == "ENG-1" for item in status_changes["moved_to_done_issues"]))
        self.assertTrue(any(item["key"] == "ENG-5" for item in status_changes["moved_to_done_issues"]))
        self.assertEqual(report["metrics"]["moved_to_done_count"], 2)
        self.assertEqual(report["metrics"]["currently_done_count"], 3)


if __name__ == "__main__":
    unittest.main()
