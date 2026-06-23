import datetime as dt
import re
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def parse_date(date_str: Optional[str]) -> Optional[dt.date]:
    if not date_str:
        return None
    return dt.datetime.strptime(date_str, "%Y-%m-%d").date()


def default_date_range(lookback_days: int) -> Tuple[dt.date, dt.date]:
    end = dt.date.today()
    start = end - dt.timedelta(days=lookback_days)
    return start, end


def effective_workweek(start: dt.date) -> Tuple[dt.date, dt.date]:
    monday = start - dt.timedelta(days=start.weekday())
    friday = monday + dt.timedelta(days=4)
    return monday, friday


def build_worklog_jql(team_ids: List[str], start: dt.date, end: dt.date, additional_jql: str = "") -> str:
    quoted_ids = ", ".join([f'"{member_id}"' for member_id in team_ids])
    clauses = [
        f"worklogAuthor in ({quoted_ids})",
        f'worklogDate >= "{start.isoformat()}"',
        f'worklogDate <= "{end.isoformat()}"',
    ]
    if additional_jql:
        clauses.append(f"({additional_jql})")
    return " AND ".join(clauses)


def extract_adf_text(adf: Any) -> str:
    if adf is None:
        return ""
    if isinstance(adf, str):
        return adf.strip()

    texts: List[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "text" and "text" in node:
                texts.append(node["text"])
            for val in node.values():
                walk(val)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(adf)
    return " ".join(" ".join(texts).split())


def normalize_issue(raw_issue: Dict[str, Any], epic_link_field: str):
    from .models import JiraIssue

    fields = raw_issue.get("fields", {})
    issue_type = (fields.get("issuetype") or {}).get("name", "")
    parent = fields.get("parent") or {}

    epic_key = None
    if fields.get(epic_link_field):
        epic_key = fields.get(epic_link_field)
    elif parent and ((parent.get("fields") or {}).get("issuetype") or {}).get("name", "") == "Epic":
        epic_key = parent.get("key")

    reporter = fields.get("reporter") or {}
    assignee = fields.get("assignee") or {}

    return JiraIssue(
        key=raw_issue.get("key", ""),
        summary=fields.get("summary", ""),
        description=extract_adf_text(fields.get("description")),
        issue_type=issue_type,
        is_subtask=bool((fields.get("issuetype") or {}).get("subtask", False)),
        status=((fields.get("status") or {}).get("name") or ""),
        assignee=assignee.get("displayName", "Unassigned"),
        reporter=reporter.get("displayName", "Unknown"),
        reporter_account_id=reporter.get("accountId", ""),
        parent_key=parent.get("key"),
        epic_key=epic_key,
    )


def in_date_range(iso_datetime: str, start: dt.date, end: dt.date) -> bool:
    if not iso_datetime:
        return False
    parsed_date = dt.datetime.fromisoformat(iso_datetime.replace("Z", "+00:00")).date()
    return start <= parsed_date <= end


def collect_user_identifiers(user_obj: Dict[str, Any]) -> List[str]:
    candidates = [
        user_obj.get("accountId"),
        user_obj.get("key"),
        user_obj.get("name"),
        user_obj.get("displayName"),
        user_obj.get("emailAddress"),
    ]
    identifiers: List[str] = []
    seen = set()
    for candidate in candidates:
        if not candidate:
            continue
        value = str(candidate).strip()
        if not value:
            continue
        folded = value.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        identifiers.append(value)
    return identifiers


def today_us_eastern() -> str:
    try:
        return dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    except ZoneInfoNotFoundError:
        return dt.date.today().isoformat()


def format_long_date(date_obj: dt.date) -> str:
    return f"{date_obj.strftime('%B')} {date_obj.day}, {date_obj.year}"


def week_range_label(start: dt.date, end: dt.date) -> str:
    return f"{format_long_date(start)} to {format_long_date(end)}"


def sanitize_summary_text(text: str, week_range: Optional[str] = None) -> str:
    if not text:
        return text
    date_value = week_range or today_us_eastern()
    sanitized = text
    for token in [
        "[Insert Date]",
        "[insert date]",
        "insert_date",
        "INSERT_DATE",
        "[Today's Date]",
        "[Today’s Date]",
        "[today's date]",
    ]:
        sanitized = sanitized.replace(token, date_value)

    sanitized = re.sub(r"\*\*Date:\*\*\s*.*", f"**Date Range:** {date_value}", sanitized)
    return sanitized


def clean_executive_summary(text: str, week_range: str) -> str:
    sanitized = sanitize_summary_text(text, week_range)
    lines = sanitized.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines:
        first_line = lines[0].strip().lower().strip("*# ")
        if "executive summary" in first_line or "executive weekly summary" in first_line:
            lines = lines[1:]
            while lines and not lines[0].strip():
                lines.pop(0)
    return "\n".join(lines).strip()


def escape_md_cell(value: str) -> str:
    normalized = re.sub(r"\s+", " ", str(value or "")).strip()
    return normalized.replace("|", "\\|")


def limit_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words])


def extract_worklog_text(worklog: Dict[str, Any]) -> str:
    comment_text = extract_adf_text(worklog.get("comment"))
    started = worklog.get("started", "")
    time_spent = worklog.get("timeSpent", "")
    time_seconds = worklog.get("timeSpentSeconds", "")
    return (
        f"started={started}; time_spent={time_spent}; "
        f"time_spent_seconds={time_seconds}; comment={comment_text or 'No comment'}"
    )
