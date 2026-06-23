import argparse
import csv
import datetime as dt
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
import yaml


API_RESPONSE_LOGS: List[Dict[str, str]] = []


class ConfigError(Exception):
    pass


def _resolve_env(value: Any) -> Any:
    if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
        env_key = value[2:-1]
        return os.getenv(env_key, "")
    return value


def _resolve_env_recursive(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: _resolve_env_recursive(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_resolve_env_recursive(v) for v in data]
    return _resolve_env(data)


def _normalize_ssl_verify(value: Any) -> Any:
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
        return value
    return True


def load_dotenv_file(path: str) -> None:
    dotenv_path = Path(path)
    if not dotenv_path.exists():
        return

    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue

        if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
            value = value[1:-1]

        os.environ.setdefault(key, value)


def _log_api_response(prefix: str, payload: Any, enabled: bool, max_chars: int = 4000) -> None:
    if not enabled:
        return
    try:
        text = json.dumps(payload, ensure_ascii=False)
    except TypeError:
        text = str(payload)
    source = "other"
    if prefix.startswith("Jira"):
        source = "jira"
    elif prefix.startswith("LLM"):
        source = "llm"

    API_RESPONSE_LOGS.append(
        {
            "timestamp": dt.datetime.utcnow().isoformat(),
            "source": source,
            "prefix": prefix,
            "payload": text,
        }
    )
    if len(text) > max_chars:
        text = text[:max_chars] + " ...<truncated>"
    print(f"[API] {prefix}: {text}")


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = _resolve_env_recursive(raw)

    jira = cfg.get("jira", {})
    if not jira.get("base_url"):
        raise ConfigError("jira.base_url is required.")

    auth_mode = jira.get("auth_mode", "basic")
    if auth_mode not in {"basic", "bearer"}:
        raise ConfigError("jira.auth_mode must be one of: basic, bearer")
    if auth_mode == "basic" and (not jira.get("email") or not jira.get("api_token")):
        raise ConfigError("For basic auth, jira.email and jira.api_token are required.")
    if auth_mode == "bearer" and not jira.get("api_token"):
        raise ConfigError("For bearer auth, jira.api_token is required.")
    jira["ssl_verify"] = _normalize_ssl_verify(jira.get("ssl_verify", True))

    team_ids = jira.get("team_member_user_ids") or jira.get("team_member_account_ids")
    if not team_ids:
        raise ConfigError("jira.team_member_user_ids must contain at least one user id.")
    jira["team_member_user_ids"] = team_ids
    jira["ignore_issue_keys"] = [str(k).strip() for k in jira.get("ignore_issue_keys", []) if str(k).strip()]

    output_order = jira.get("team_member_output_order", [])
    if output_order:
        team_id_set = set(team_ids)
        ordered = [str(k).strip() for k in output_order if str(k).strip() and str(k).strip() in team_id_set]
        remaining = [member_id for member_id in team_ids if member_id not in ordered]
        jira["team_member_output_order"] = ordered + remaining
    else:
        jira["team_member_output_order"] = list(team_ids)

    llm = cfg.get("llm", {})
    if llm.get("enabled", True) and (not llm.get("api_key") or not llm.get("model")):
        raise ConfigError("When llm.enabled=true, llm.api_key and llm.model are required.")

    debug = cfg.get("debug", {})
    debug["log_api_responses"] = bool(debug.get("log_api_responses", True))
    cfg["debug"] = debug

    llm["ssl_verify"] = _normalize_ssl_verify(llm.get("ssl_verify", jira.get("ssl_verify", True)))
    llm["log_api_responses"] = bool(llm.get("log_api_responses", debug["log_api_responses"]))

    return cfg


def parse_date(date_str: Optional[str]) -> Optional[dt.date]:
    if not date_str:
        return None
    return dt.datetime.strptime(date_str, "%Y-%m-%d").date()


def default_date_range(lookback_days: int) -> Tuple[dt.date, dt.date]:
    end = dt.date.today()
    start = end - dt.timedelta(days=lookback_days)
    return start, end


def build_worklog_jql(team_ids: List[str], start: dt.date, end: dt.date, additional_jql: str = "") -> str:
    quoted_ids = ", ".join([f'"{i}"' for i in team_ids])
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


class JiraClient:
    def __init__(
        self,
        base_url: str,
        auth_mode: str,
        api_token: str,
        email: Optional[str] = None,
        rest_api_version: str = "2",
        ssl_verify: Any = True,
        log_api_responses: bool = False,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_root = f"/rest/api/{rest_api_version}"
        self.session = requests.Session()
        if auth_mode == "basic":
            if not email:
                raise ConfigError("email is required for basic Jira auth")
            self.session.auth = (email, api_token)
        elif auth_mode == "bearer":
            self.session.headers.update({"Authorization": f"Bearer {api_token}"})
        else:
            raise ConfigError(f"Unsupported Jira auth_mode: {auth_mode}")
        self.session.headers.update({"Accept": "application/json"})
        self.session.verify = ssl_verify
        self.log_api_responses = log_api_responses

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        resp = self.session.get(url, params=params, timeout=45)
        resp.raise_for_status()
        payload = resp.json()
        _log_api_response(f"Jira GET {path} status={resp.status_code}", payload, self.log_api_responses)
        return payload

    def search_issues(self, jql: str, fields: List[str]) -> List[Dict[str, Any]]:
        start_at = 0
        max_results = 100
        all_issues: List[Dict[str, Any]] = []

        while True:
            payload = self._get(
                f"{self.api_root}/search",
                params={
                    "jql": jql,
                    "startAt": start_at,
                    "maxResults": max_results,
                    "fields": ",".join(fields),
                },
            )
            issues = payload.get("issues", [])
            all_issues.extend(issues)

            total = payload.get("total", 0)
            start_at += len(issues)
            if start_at >= total or not issues:
                break

        return all_issues

    def get_issue_worklogs(self, issue_key: str) -> List[Dict[str, Any]]:
        start_at = 0
        max_results = 100
        worklogs: List[Dict[str, Any]] = []

        while True:
            payload = self._get(
                f"{self.api_root}/issue/{issue_key}/worklog",
                params={"startAt": start_at, "maxResults": max_results},
            )
            batch = payload.get("worklogs", [])
            worklogs.extend(batch)
            total = payload.get("total", 0)
            start_at += len(batch)
            if start_at >= total or not batch:
                break

        return worklogs


def normalize_issue(raw_issue: Dict[str, Any], epic_link_field: str) -> JiraIssue:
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
    d = dt.datetime.fromisoformat(iso_datetime.replace("Z", "+00:00")).date()
    return start <= d <= end


def _extract_user_identifier(user_obj: Dict[str, Any]) -> str:
    return user_obj.get("accountId") or user_obj.get("key") or user_obj.get("name") or ""


def _collect_user_identifiers(user_obj: Dict[str, Any]) -> List[str]:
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


def _today_us_eastern() -> str:
    try:
        return dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    except ZoneInfoNotFoundError:
        return dt.date.today().isoformat()


def _format_long_date(date_obj: dt.date) -> str:
    return f"{date_obj.strftime('%B')} {date_obj.day}, {date_obj.year}"


def _week_range_label(start: dt.date, end: dt.date) -> str:
    return f"{_format_long_date(start)} to {_format_long_date(end)}"


def _sanitize_summary_text(text: str, week_range_label: Optional[str] = None) -> str:
    if not text:
        return text
    today = _today_us_eastern()
    date_value = week_range_label or today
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


def _clean_executive_summary(text: str, week_range: str) -> str:
    sanitized = _sanitize_summary_text(text, week_range)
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


def _escape_md_cell(value: str) -> str:
    normalized = re.sub(r"\s+", " ", str(value or "")).strip()
    return normalized.replace("|", "\\|")


def _limit_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words])


def _extract_worklog_text(worklog: Dict[str, Any]) -> str:
    comment_text = extract_adf_text(worklog.get("comment"))
    started = worklog.get("started", "")
    time_spent = worklog.get("timeSpent", "")
    time_seconds = worklog.get("timeSpentSeconds", "")
    return (
        f"started={started}; time_spent={time_spent}; "
        f"time_spent_seconds={time_seconds}; comment={comment_text or 'No comment'}"
    )


def summarize_ticket_worklog_details_with_llm(
    llm_cfg: Dict[str, Any], member_name: str, ticket: Dict[str, Any], worklog_entries: List[str]
) -> Tuple[str, str]:
    worklog_blob = "\n".join([f"- {entry}" for entry in worklog_entries]) or "- No worklog comments available"

    system_prompt = (
        "You summarize Jira ticket execution details for leadership reporting. "
        "You must stay faithful to provided description and worklog entries."
    )
    user_prompt = (
        "Return strict JSON with keys worklog_summary and theme. "
        "worklog_summary: up to 200 words, factual summary of work logs. "
        "theme: short phrase (max 12 words) describing ticket theme.\n\n"
        f"Person: {member_name}\n"
        f"Ticket: {ticket.get('key', '')} - {ticket.get('summary', '')}\n"
        f"Description: {ticket.get('description', '')}\n"
        f"Current status: {ticket.get('status', '')}\n"
        f"Worklogs:\n{worklog_blob}"
    )

    url = llm_cfg["base_url"].rstrip("/") + "/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {llm_cfg['api_key']}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": llm_cfg["model"],
        "temperature": llm_cfg.get("temperature", 0.2),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {"type": "json_object"},
    }

    resp = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=60,
        verify=llm_cfg.get("ssl_verify", True),
    )
    resp.raise_for_status()
    data = resp.json()
    _log_api_response("LLM chat completion (ticket details) status=200", data, llm_cfg.get("log_api_responses", False))

    content = data["choices"][0]["message"]["content"].strip()
    parsed = json.loads(content)
    summary = _limit_words(str(parsed.get("worklog_summary", "")).strip(), 200)
    theme = _limit_words(str(parsed.get("theme", "")).strip(), 12)
    return summary or "No worklog summary generated.", theme or "Theme unavailable"


def write_api_response_csvs(output_dir: Path) -> Tuple[Path, Path]:
    jira_csv = output_dir / "jira_api_responses.csv"
    llm_csv = output_dir / "llm_api_responses.csv"

    jira_rows = [row for row in API_RESPONSE_LOGS if row.get("source") == "jira"]
    llm_rows = [row for row in API_RESPONSE_LOGS if row.get("source") == "llm"]

    for path, rows in [(jira_csv, jira_rows), (llm_csv, llm_rows)]:
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["timestamp", "source", "prefix", "payload"])
            writer.writeheader()
            writer.writerows(rows)

    return jira_csv, llm_csv


def _write_bar_chart_png(data: Dict[str, int], title: str, x_label: str, y_label: str, output_path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    labels = list(data.keys())
    values = list(data.values())

    fig_height = max(4, min(14, int(len(labels) * 0.5) + 2))
    fig, ax = plt.subplots(figsize=(14, fig_height))

    if values:
        bars = ax.barh(labels, values, color="#2563eb")
        for bar, val in zip(bars, values):
            ax.text(val + 0.1, bar.get_y() + bar.get_height() / 2, str(val), va="center", fontsize=9)
    else:
        ax.text(0.5, 0.5, "No data", ha="center", va="center", transform=ax.transAxes, fontsize=12)

    ax.set_title(title)
    ax.set_xlabel(x_label)
    ax.set_ylabel(y_label)
    ax.grid(axis="x", linestyle="--", alpha=0.3)
    ax.invert_yaxis()
    plt.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def summarize_with_llm(llm_cfg: Dict[str, Any], member_name: str, word_count: int, items: List[Dict[str, Any]]) -> str:
    if not items:
        return "No ticket activity found for this period."

    bullet_data = "\n".join(
        [
            f"- {it['key']}: {it['summary']} | Type={it['issue_type']} | Status={it['status']} | Epic={it['epic_key'] or 'None'} | Reporter={it['reporter']} | Notes={it['description'][:500]}"
            for it in items
        ]
    )

    system_prompt = (
        "You summarize weekly engineering delivery updates for leadership. "
        "Be factual, concise, and outcome-focused."
    )
    user_prompt = (
        f"Create a weekly contribution summary for {member_name} in up to {word_count} words. "
        "Include key delivered outcomes, notable themes, and risk/blocker signals if present. "
        "Do not summarize based on the Jira project name, the project of a ticket is not that important.  "
        "Read the descriptions for each ticket, and find common patterns and themes and use that to construct a summary."
        "Do not write insert_date, just use today's date based on US eastern timezone"
        "Do not invent details.\n\n"
        f"Ticket data:\n{bullet_data}"
    )

    url = llm_cfg["base_url"].rstrip("/") + "/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {llm_cfg['api_key']}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": llm_cfg["model"],
        "temperature": llm_cfg.get("temperature", 0.2),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    resp = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=60,
        verify=llm_cfg.get("ssl_verify", True),
    )
    resp.raise_for_status()
    data = resp.json()
    _log_api_response("LLM chat completion (individual) status=200", data, llm_cfg.get("log_api_responses", False))
    return data["choices"][0]["message"]["content"].strip()


def summarize_executive_with_llm(
    llm_cfg: Dict[str, Any], word_count: int, member_summaries: Dict[str, Any], requester_counts: Counter
) -> str:
    per_member_lines = []
    for member_id, data in member_summaries.items():
        per_member_lines.append(
            f"- {data['member_name']} ({member_id}): {data['ticket_count']} tickets | "
            f"Sample: {', '.join([t['key'] for t in data['tickets'][:5]]) or 'None'}"
        )
    requester_lines = [f"- {name}: {count}" for name, count in requester_counts.most_common(15)]

    system_prompt = (
        "You summarize engineering delivery for senior leadership. "
        "Emphasize outcomes, throughput, dependency patterns, and key risks."
    )
    user_prompt = (
        f"Write an executive weekly summary in up to {word_count} words. "
        "Cover team-level highlights, throughput themes, requester distribution insights, "
        "and any evident risks/blockers. Do not invent details.\n\n"
        f"Per-member stats:\n{chr(10).join(per_member_lines)}\n\n"
        f"Requester counts:\n{chr(10).join(requester_lines)}"
    )

    url = llm_cfg["base_url"].rstrip("/") + "/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {llm_cfg['api_key']}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": llm_cfg["model"],
        "temperature": llm_cfg.get("temperature", 0.2),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    resp = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=60,
        verify=llm_cfg.get("ssl_verify", True),
    )
    resp.raise_for_status()
    data = resp.json()
    _log_api_response("LLM chat completion (executive) status=200", data, llm_cfg.get("log_api_responses", False))
    return data["choices"][0]["message"]["content"].strip()


def build_report(config: Dict[str, Any], start: dt.date, end: dt.date) -> Dict[str, Any]:
    jira_cfg = config["jira"]
    llm_cfg = config.get("llm", {})
    report_cfg = config.get("report", {})
    debug_cfg = config.get("debug", {})

    team_ids = jira_cfg["team_member_user_ids"]
    ordered_member_ids = jira_cfg.get("team_member_output_order", team_ids)
    ignore_issue_keys = {k.upper() for k in jira_cfg.get("ignore_issue_keys", [])}
    team_id_lookup = {str(member_id).strip().casefold(): str(member_id).strip() for member_id in team_ids}
    week_range = _week_range_label(start, end)
    epic_link_field = jira_cfg.get("epic_link_field", "customfield_10014")
    rest_api_version = str(jira_cfg.get("rest_api_version", "2"))

    jql = build_worklog_jql(team_ids, start, end, jira_cfg.get("additional_jql", ""))

    fields = [
        "summary",
        "description",
        "issuetype",
        "status",
        "assignee",
        "reporter",
        "parent",
        epic_link_field,
    ]

    client = JiraClient(
        base_url=jira_cfg["base_url"],
        auth_mode=jira_cfg.get("auth_mode", "basic"),
        api_token=jira_cfg["api_token"],
        email=jira_cfg.get("email"),
        rest_api_version=rest_api_version,
        ssl_verify=jira_cfg.get("ssl_verify", True),
        log_api_responses=bool(debug_cfg.get("log_api_responses", False)),
    )

    raw_issues = client.search_issues(jql, fields)
    normalized = [
        issue for issue in [normalize_issue(i, epic_link_field) for i in raw_issues] if issue.key.upper() not in ignore_issue_keys
    ]

    member_ticket_map: Dict[str, Dict[str, JiraIssue]] = defaultdict(dict)
    member_ticket_worklogs: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
    member_names: Dict[str, str] = {}
    requester_counts = Counter()
    observed_author_identifiers = Counter()

    for issue in normalized:
        requester_counts[issue.reporter] += 1

        try:
            worklogs = client.get_issue_worklogs(issue.key)
        except requests.HTTPError:
            worklogs = []

        for w in worklogs:
            author = w.get("author") or {}
            author_identifiers = _collect_user_identifiers(author)
            for identifier in author_identifiers:
                observed_author_identifiers[identifier] += 1

            matched_member_id = None
            for identifier in author_identifiers:
                if identifier.casefold() in team_id_lookup:
                    matched_member_id = team_id_lookup[identifier.casefold()]
                    break

            if not matched_member_id:
                continue
            if not in_date_range(w.get("started", ""), start, end):
                continue

            member_names[matched_member_id] = author.get("displayName", matched_member_id)
            member_ticket_map[matched_member_id][issue.key] = issue
            member_ticket_worklogs[matched_member_id][issue.key].append(_extract_worklog_text(w))

    if debug_cfg.get("log_api_responses", False):
        _log_api_response(
            "Observed Jira worklog author identifiers (top 30)",
            dict(observed_author_identifiers.most_common(30)),
            True,
        )

    summary_word_count = int(report_cfg.get("summary_word_count", 500))
    member_summaries = {}

    for member_id in ordered_member_ids:
        member_name = member_names.get(member_id, member_id)
        issues = list(member_ticket_map.get(member_id, {}).values())

        issue_payload = [
            {
                "key": i.key,
                "summary": i.summary,
                "description": i.description,
                "issue_type": i.issue_type,
                "status": i.status,
                "is_subtask": i.is_subtask,
                "epic_key": i.epic_key,
                "reporter": i.reporter,
                "parent_key": i.parent_key,
            }
            for i in issues
        ]

        if llm_cfg.get("enabled", True):
            try:
                text = summarize_with_llm(llm_cfg, member_name, summary_word_count, issue_payload)
            except Exception as exc:
                text = f"LLM summary failed: {exc}.\n\nFallback ticket list:\n" + "\n".join(
                    [f"- {x['key']}: {x['summary']}" for x in issue_payload]
                )
        else:
            text = "\n".join([f"- {x['key']}: {x['summary']}" for x in issue_payload]) or "No ticket activity found."

        text = _sanitize_summary_text(text, week_range)

        member_summaries[member_id] = {
            "member_name": member_name,
            "ticket_count": len(issue_payload),
            "tickets": issue_payload,
            "summary": text,
        }

    executive_summary = ""
    if llm_cfg.get("enabled", True):
        try:
            executive_summary = summarize_executive_with_llm(
                llm_cfg, summary_word_count, member_summaries, requester_counts
            )
        except Exception as exc:
            executive_summary = (
                f"Executive summary generation failed: {exc}. "
                "See individual summaries and metrics below."
            )
    else:
        total_tickets = sum([v["ticket_count"] for v in member_summaries.values()])
        top_requesters = ", ".join([f"{k} ({v})" for k, v in requester_counts.most_common(5)]) or "None"
        executive_summary = (
            f"Team worked {total_tickets} unique tickets in this period. "
            f"Top requesters: {top_requesters}."
        )

    executive_summary = _clean_executive_summary(executive_summary, week_range)

    detailed_ticket_rows = []
    for member_id in ordered_member_ids:
        member_name = member_summaries[member_id]["member_name"]
        for ticket in member_summaries[member_id]["tickets"]:
            worklog_entries = member_ticket_worklogs.get(member_id, {}).get(ticket["key"], [])
            worklog_summary = _limit_words(" ".join(worklog_entries), 200) or "No worklog entries found."
            theme = "Theme unavailable"

            if llm_cfg.get("enabled", True):
                try:
                    worklog_summary, theme = summarize_ticket_worklog_details_with_llm(
                        llm_cfg, member_name, ticket, worklog_entries
                    )
                except Exception as exc:
                    theme = f"LLM theme failed: {exc}"

            detailed_ticket_rows.append(
                {
                    "person": member_name,
                    "jira_id": ticket.get("key", ""),
                    "jira_title": ticket.get("summary", ""),
                    "jira_description": ticket.get("description", ""),
                    "worklog_summary_200": worklog_summary,
                    "current_status": ticket.get("status") or "Unknown",
                    "ticket_theme": theme or "Theme unavailable",
                }
            )

    return {
        "date_range": {"start": start.isoformat(), "end": end.isoformat()},
        "date_range_pretty": week_range,
        "jql": jql,
        "total_issues": len(normalized),
        "executive_summary": executive_summary,
        "member_order": ordered_member_ids,
        "member_summaries": member_summaries,
        "detailed_ticket_rows": detailed_ticket_rows,
        "metrics": {
            "tickets_worked_by_member": {
                m_id: member_summaries[m_id]["ticket_count"] for m_id in ordered_member_ids
            },
            "tickets_requested_by_reporter": dict(requester_counts.most_common()),
        },
    }


def write_outputs(report: Dict[str, Any], output_dir: Path) -> Tuple[Path, Path, Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = output_dir / "weekly_summary.json"
    with json_path.open("w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    md_path = output_dir / "weekly_summary.md"
    member_chart_path = output_dir / "tickets_worked_by_member.png"
    requester_chart_path = output_dir / "tickets_requested_by_requester.png"

    member_chart_data = {
        f"{report['member_summaries'][member_id]['member_name']} ({member_id})": count
        for member_id, count in report["metrics"]["tickets_worked_by_member"].items()
    }
    requester_chart_data = report["metrics"]["tickets_requested_by_reporter"]

    _write_bar_chart_png(
        member_chart_data,
        title="Tickets Worked by Team Member",
        x_label="Unique Tickets",
        y_label="Team Member",
        output_path=member_chart_path,
    )
    _write_bar_chart_png(
        requester_chart_data,
        title="Tickets Requested by Requester",
        x_label="Unique Tickets",
        y_label="Requester",
        output_path=requester_chart_path,
    )

    with md_path.open("w", encoding="utf-8") as f:
        f.write(f"# Data Team Update ({report.get('date_range_pretty', '')})\n\n")
        f.write("## Executive Summary\n\n")
        f.write(report.get("executive_summary", "") + "\n\n")
        f.write("## Metrics\n\n")
        f.write("### Tickets worked by team member\n")
        f.write("![Tickets Worked by Team Member](./tickets_worked_by_member.png)\n")

        f.write("\n### Tickets requested by requester\n")
        f.write("![Tickets Requested by Requester](./tickets_requested_by_requester.png)\n")

        f.write("\n## Individual Weekly Summaries\n")
        for member_id in report.get("member_order", list(report["member_summaries"].keys())):
            data = report["member_summaries"][member_id]
            f.write(f"\n### {data['member_name']} ({member_id})\n\n")
            f.write(data["summary"] + "\n")

        f.write("\n## Appendix\n")
        for member_id in report.get("member_order", list(report["member_summaries"].keys())):
            data = report["member_summaries"][member_id]
            f.write(f"\n### {data['member_name']} ({member_id})\n\n")
            f.write("| Jira ID | Title | Summary |\n")
            f.write("|---|---|---|\n")
            if not data["tickets"]:
                f.write("| - | No tickets | - |\n")
                continue
            for ticket in data["tickets"]:
                key = _escape_md_cell(ticket.get("key", ""))
                title = _escape_md_cell(ticket.get("summary", ""))
                summary = _escape_md_cell((ticket.get("description", "") or ticket.get("summary", ""))[:280])
                f.write(f"| {key} | {title} | {summary} |\n")

        f.write("\n## Detailed Ticket Worklog Table\n\n")
        f.write(
            "| Person | Ticket Jira ID | Jira Title | Jira Description | 200 Word Worklog Summary | Current Status | Ticket Theme |\n"
        )
        f.write("|---|---|---|---|---|---|---|\n")
        for row in report.get("detailed_ticket_rows", []):
            f.write(
                "| "
                + " | ".join(
                    [
                        _escape_md_cell(row.get("person", "")),
                        _escape_md_cell(row.get("jira_id", "")),
                        _escape_md_cell(row.get("jira_title", "")),
                        _escape_md_cell(row.get("jira_description", "")),
                        _escape_md_cell(row.get("worklog_summary_200", "")),
                        _escape_md_cell(row.get("current_status", "")),
                        _escape_md_cell(row.get("ticket_theme", "")),
                    ]
                )
                + " |\n"
            )

    jira_csv_path, llm_csv_path = write_api_response_csvs(output_dir)

    return json_path, md_path, jira_csv_path, llm_csv_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Jira weekly team summary and metrics.")
    parser.add_argument("--config", default="config.yaml", help="Path to config YAML")
    parser.add_argument("--env-file", default=".env", help="Path to .env file for secrets")
    parser.add_argument("--start-date", help="Start date YYYY-MM-DD")
    parser.add_argument("--end-date", help="End date YYYY-MM-DD")
    args = parser.parse_args()

    load_dotenv_file(args.env_file)
    config = load_config(args.config)
    report_cfg = config.get("report", {})

    start = parse_date(args.start_date)
    end = parse_date(args.end_date)

    if not start or not end:
        default_start, default_end = default_date_range(int(report_cfg.get("default_lookback_days", 7)))
        start = start or default_start
        end = end or default_end

    if start > end:
        raise ConfigError("start date cannot be after end date")

    report = build_report(config, start, end)

    output_dir = Path(report_cfg.get("output_dir", "./output"))
    json_path, md_path, jira_csv_path, llm_csv_path = write_outputs(report, output_dir)

    print(f"Generated report JSON: {json_path}")
    print(f"Generated report Markdown: {md_path}")
    print(f"Generated Jira API CSV: {jira_csv_path}")
    print(f"Generated LLM API CSV: {llm_csv_path}")


if __name__ == "__main__":
    main()
