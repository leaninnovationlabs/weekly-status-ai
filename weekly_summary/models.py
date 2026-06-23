from dataclasses import dataclass
from typing import Optional


@dataclass
class JiraIssue:
    key: str
    summary: str
    description: str
    issue_type: str
    is_subtask: bool
    status: str
    assignee: str
    reporter: str
    reporter_account_id: str
    parent_key: Optional[str]
    epic_key: Optional[str]
