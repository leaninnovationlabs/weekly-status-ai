import datetime as dt
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

import requests

from .api_logging import log_api_response
from .clients.jira_client import JiraClient
from .models import JiraIssue
from .prompts import PromptManager
from .services.summarizer import LlmSummarizer
from .utils import (
    build_worklog_jql,
    clean_executive_summary,
    collect_user_identifiers,
    extract_worklog_text,
    in_date_range,
    limit_words,
    normalize_issue,
    sanitize_summary_text,
    week_range_label,
)


def fetch_jira_dataset(config: Dict[str, Any], start, end) -> Dict[str, Any]:
    jira_cfg = config["jira"]
    debug_cfg = config.get("debug", {})
    team_ids = jira_cfg["team_member_user_ids"]
    ignore_issue_keys = {key.upper() for key in jira_cfg.get("ignore_issue_keys", [])}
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
    worklogs_by_issue: Dict[str, List[Dict[str, Any]]] = {}
    for raw_issue in raw_issues:
        issue_key = raw_issue.get("key", "")
        if not issue_key or issue_key.upper() in ignore_issue_keys:
            continue
        try:
            worklogs = client.get_issue_worklogs(issue_key)
        except requests.HTTPError:
            worklogs = []
        worklogs_by_issue[issue_key] = worklogs

    return {
        "jql": jql,
        "fields": fields,
        "issues": raw_issues,
        "worklogs_by_issue": worklogs_by_issue,
    }


def _extract_issue_status_map(raw_issues: List[Dict[str, Any]], ignore_issue_keys: set[str], epic_link_field: str) -> Dict[str, Dict[str, str]]:
    status_map: Dict[str, Dict[str, str]] = {}
    for issue in [normalize_issue(raw_issue, epic_link_field) for raw_issue in raw_issues]:
        if issue.key.upper() in ignore_issue_keys:
            continue
        status_map[issue.key] = {
            "summary": issue.summary,
            "status": issue.status or "Unknown",
            "assignee": issue.assignee or "Unassigned",
        }
    return status_map


def build_report(
    config: Dict[str, Any],
    start,
    end,
    jira_data: Optional[Dict[str, Any]] = None,
    prior_jira_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    jira_cfg = config["jira"]
    llm_cfg = config.get("llm", {})
    report_cfg = config.get("report", {})
    debug_cfg = config.get("debug", {})

    team_ids = jira_cfg["team_member_user_ids"]
    ordered_member_ids = jira_cfg.get("team_member_output_order", team_ids)
    ignore_issue_keys = {key.upper() for key in jira_cfg.get("ignore_issue_keys", [])}
    team_id_lookup = {str(member_id).strip().casefold(): str(member_id).strip() for member_id in team_ids}
    week_range = week_range_label(start, end)
    epic_link_field = jira_cfg.get("epic_link_field", "customfield_10014")
    jql = build_worklog_jql(team_ids, start, end, jira_cfg.get("additional_jql", ""))

    if jira_data is None:
        jira_data = fetch_jira_dataset(config, start, end)

    raw_issues = jira_data.get("issues", [])
    worklogs_by_issue = jira_data.get("worklogs_by_issue", {})
    if jira_data.get("jql"):
        jql = jira_data["jql"]

    prompt_manager = PromptManager(config.get("prompts", {}))
    summarizer = LlmSummarizer(llm_cfg=llm_cfg, prompt_manager=prompt_manager)
    normalized: List[JiraIssue] = [
        issue
        for issue in [normalize_issue(raw_issue, epic_link_field) for raw_issue in raw_issues]
        if issue.key.upper() not in ignore_issue_keys
    ]

    member_ticket_map: Dict[str, Dict[str, JiraIssue]] = defaultdict(dict)
    member_ticket_worklogs: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
    member_names: Dict[str, str] = {}
    requester_counts = Counter()
    internal_requester_counts = Counter()
    external_requester_counts = Counter()
    observed_author_identifiers = Counter()
    raw_issue_by_key = {raw_issue.get("key", ""): raw_issue for raw_issue in raw_issues}

    for issue in normalized:
        requester_counts[issue.reporter] += 1
        raw_issue = raw_issue_by_key.get(issue.key, {})
        reporter_obj = (raw_issue.get("fields") or {}).get("reporter") or {}
        reporter_identifiers = collect_user_identifiers(reporter_obj)
        is_internal_requester = any(identifier.casefold() in team_id_lookup for identifier in reporter_identifiers)
        if is_internal_requester:
            internal_requester_counts[issue.reporter] += 1
        else:
            external_requester_counts[issue.reporter] += 1
        worklogs = worklogs_by_issue.get(issue.key, [])

        for worklog in worklogs:
            author = worklog.get("author") or {}
            author_identifiers = collect_user_identifiers(author)
            for identifier in author_identifiers:
                observed_author_identifiers[identifier] += 1

            matched_member_id = None
            for identifier in author_identifiers:
                if identifier.casefold() in team_id_lookup:
                    matched_member_id = team_id_lookup[identifier.casefold()]
                    break

            if not matched_member_id:
                continue
            if not in_date_range(worklog.get("started", ""), start, end):
                continue

            member_names[matched_member_id] = author.get("displayName", matched_member_id)
            member_ticket_map[matched_member_id][issue.key] = issue
            member_ticket_worklogs[matched_member_id][issue.key].append(extract_worklog_text(worklog))

    if debug_cfg.get("log_api_responses", False):
        log_api_response(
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
                "key": issue.key,
                "summary": issue.summary,
                "description": issue.description,
                "issue_type": issue.issue_type,
                "status": issue.status,
                "is_subtask": issue.is_subtask,
                "epic_key": issue.epic_key,
                "reporter": issue.reporter,
                "parent_key": issue.parent_key,
            }
            for issue in issues
        ]

        if llm_cfg.get("enabled", True):
            try:
                text = summarizer.summarize_individual(member_name, summary_word_count, issue_payload)
            except Exception as exc:
                text = f"LLM summary failed: {exc}.\n\nFallback ticket list:\n" + "\n".join(
                    [f"- {item['key']}: {item['summary']}" for item in issue_payload]
                )
        else:
            text = "\n".join([f"- {item['key']}: {item['summary']}" for item in issue_payload]) or "No ticket activity found."

        text = sanitize_summary_text(text, week_range)
        member_summaries[member_id] = {
            "member_name": member_name,
            "ticket_count": len(issue_payload),
            "tickets": issue_payload,
            "summary": text,
        }

    if llm_cfg.get("enabled", True):
        try:
            executive_summary = summarizer.summarize_executive(summary_word_count, member_summaries, requester_counts)
        except Exception as exc:
            executive_summary = f"Executive summary generation failed: {exc}. See individual summaries and metrics below."
    else:
        total_tickets = sum([value["ticket_count"] for value in member_summaries.values()])
        top_requesters = ", ".join([f"{name} ({count})" for name, count in requester_counts.most_common(5)]) or "None"
        executive_summary = f"Team worked {total_tickets} unique tickets in this period. Top requesters: {top_requesters}."

    executive_summary = clean_executive_summary(executive_summary, week_range)

    detailed_ticket_rows = []
    for member_id in ordered_member_ids:
        member_name = member_summaries[member_id]["member_name"]
        for ticket in member_summaries[member_id]["tickets"]:
            worklog_entries = member_ticket_worklogs.get(member_id, {}).get(ticket["key"], [])
            worklog_summary = limit_words(" ".join(worklog_entries), 200) or "No worklog entries found."
            theme = "Theme unavailable"

            if llm_cfg.get("enabled", True):
                try:
                    worklog_summary, theme = summarizer.summarize_ticket_worklog_details(member_name, ticket, worklog_entries)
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

    normalized_by_key = {issue.key: issue for issue in normalized}
    current_status_map = {
        issue.key: {
            "summary": issue.summary,
            "status": issue.status or "Unknown",
            "assignee": issue.assignee or "Unassigned",
        }
        for issue in normalized
    }

    prior_status_map: Dict[str, Dict[str, str]] = {}
    previous_week_range = {
        "start": (start - dt.timedelta(days=7)).isoformat(),
        "end": (end - dt.timedelta(days=7)).isoformat(),
    }
    if prior_jira_data:
        prior_status_map = _extract_issue_status_map(
            prior_jira_data.get("issues", []),
            ignore_issue_keys,
            epic_link_field,
        )
        if prior_jira_data.get("effective_start_date") and prior_jira_data.get("effective_end_date"):
            previous_week_range = {
                "start": str(prior_jira_data.get("effective_start_date")),
                "end": str(prior_jira_data.get("effective_end_date")),
            }

    changed_statuses = []
    moved_to_done = []
    transitions = Counter()
    currently_done = [
        {
            "key": issue_key,
            "summary": item["summary"],
            "status": item["status"],
            "assignee": item.get("assignee", "Unassigned"),
        }
        for issue_key, item in sorted(current_status_map.items(), key=lambda pair: pair[0])
        if item["status"].casefold() == "done"
    ]
    compared_issue_keys = sorted(set(current_status_map.keys()) & set(prior_status_map.keys()))
    for issue_key in compared_issue_keys:
        current_item = current_status_map[issue_key]
        prior_item = prior_status_map[issue_key]
        current_status = current_item["status"]
        prior_status = prior_item["status"]

        if current_status == prior_status:
            continue

        transition_key = f"{prior_status} -> {current_status}"
        transitions[transition_key] += 1
        change_item = {
            "key": issue_key,
            "summary": current_item["summary"],
            "from_status": prior_status,
            "to_status": current_status,
            "assignee": current_item.get("assignee", "Unassigned"),
        }
        changed_statuses.append(change_item)
        if current_status.casefold() == "done" and prior_status.casefold() != "done":
            moved_to_done.append(change_item)

    internal_requested_issues = []
    seen_internal_issue_keys = set()
    for issue in normalized:
        raw_issue = raw_issue_by_key.get(issue.key, {})
        reporter_obj = (raw_issue.get("fields") or {}).get("reporter") or {}
        reporter_identifiers = collect_user_identifiers(reporter_obj)
        is_internal_requester = any(identifier.casefold() in team_id_lookup for identifier in reporter_identifiers)
        if not is_internal_requester:
            continue
        if issue.key in seen_internal_issue_keys:
            continue
        seen_internal_issue_keys.add(issue.key)
        internal_requested_issues.append(issue)

    epic_grouped: Dict[str, List[JiraIssue]] = defaultdict(list)
    parent_grouped: Dict[str, List[JiraIssue]] = defaultdict(list)
    standalone_issues: List[JiraIssue] = []
    for issue in internal_requested_issues:
        if issue.epic_key:
            epic_grouped[issue.epic_key].append(issue)
        elif issue.parent_key:
            parent_grouped[issue.parent_key].append(issue)
        else:
            standalone_issues.append(issue)

    strategic_initiatives = {
        "parent_epics": [
            {
                "epic_key": epic_key,
                "epic_summary": (normalized_by_key.get(epic_key).summary if normalized_by_key.get(epic_key) else ""),
                "issues": [
                    {"key": child.key, "summary": child.summary, "status": child.status} for child in sorted(children, key=lambda item: item.key)
                ],
            }
            for epic_key, children in sorted(epic_grouped.items(), key=lambda item: item[0])
        ],
        "parent_issues": [
            {
                "parent_key": parent_key,
                "parent_summary": (normalized_by_key.get(parent_key).summary if normalized_by_key.get(parent_key) else ""),
                "subtasks": [
                    {"key": child.key, "summary": child.summary, "status": child.status} for child in sorted(children, key=lambda item: item.key)
                ],
            }
            for parent_key, children in sorted(parent_grouped.items(), key=lambda item: item[0])
        ],
        "standalone_issues": [
            {"key": issue.key, "summary": issue.summary, "status": issue.status} for issue in sorted(standalone_issues, key=lambda item: item.key)
        ],
    }

    return {
        "date_range": {"start": start.isoformat(), "end": end.isoformat()},
        "date_range_pretty": week_range,
        "jql": jql,
        "total_issues": len(normalized),
        "executive_summary": executive_summary,
        "member_order": ordered_member_ids,
        "member_summaries": member_summaries,
        "detailed_ticket_rows": detailed_ticket_rows,
        "strategic_initiatives": strategic_initiatives,
        "status_changes": {
            "previous_week": previous_week_range,
            "compared_issue_count": len(compared_issue_keys),
            "changed_status_count": len(changed_statuses),
            "moved_to_done_count": len(moved_to_done),
            "transition_counts": dict(transitions.most_common()),
            "changed_issues": changed_statuses,
            "moved_to_done_issues": moved_to_done,
            "currently_done_issues": currently_done,
        },
        "metrics": {
            "tickets_worked_by_member": {member_id: member_summaries[member_id]["ticket_count"] for member_id in ordered_member_ids},
            "tickets_requested_by_reporter": dict(requester_counts.most_common()),
            "external_requested_tickets": dict(external_requester_counts.most_common()),
            "internal_requested_tickets": dict(internal_requester_counts.most_common()),
            "status_transition_counts": dict(transitions.most_common()),
            "moved_to_done_count": len(moved_to_done),
            "currently_done_count": len(currently_done),
        },
    }
