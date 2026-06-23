import json
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Optional

from .output import render_markdown
from .prompts import PromptManager
from .services.summarizer import LlmSummarizer
from .utils import clean_executive_summary, sanitize_summary_text

SECTION_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "executive_summary": {
        "label": "Executive Summary",
        "template_keys": ["executive_system", "executive_user"],
    },
    "individual_summaries": {
        "label": "Individual Weekly Summaries",
        "template_keys": ["individual_system", "individual_user"],
    },
    "detailed_ticket_rows": {
        "label": "Detailed Ticket Worklog Table",
        "template_keys": ["ticket_worklog_system", "ticket_worklog_user"],
    },
}


def section_definitions() -> Dict[str, Dict[str, Any]]:
    return SECTION_DEFINITIONS


def load_report_for_run(run: Dict[str, Any]) -> Dict[str, Any]:
    json_path = Path(run["json_path"])
    if not json_path.exists():
        raise RuntimeError(f"Run JSON file not found: {json_path}")
    with json_path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_report_for_run(run: Dict[str, Any], report: Dict[str, Any]) -> None:
    json_path = Path(run["json_path"])
    markdown_path = Path(run["markdown_path"])
    with json_path.open("w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
    markdown_path.write_text(render_markdown(report), encoding="utf-8")


def regenerate_section(
    config: Dict[str, Any],
    report: Dict[str, Any],
    section_key: str,
    summary_word_count_override: Optional[int] = None,
) -> str:
    if section_key not in SECTION_DEFINITIONS:
        raise RuntimeError(f"Unknown section: {section_key}")

    llm_cfg = config.get("llm", {})
    if not llm_cfg.get("enabled", True):
        raise RuntimeError("llm.enabled must be true to regenerate prompt-driven sections")

    prompt_manager = PromptManager(config.get("prompts", {}))
    summarizer = LlmSummarizer(llm_cfg=llm_cfg, prompt_manager=prompt_manager)
    if summary_word_count_override is None:
        summary_word_count = int(config.get("report", {}).get("summary_word_count", 500))
    else:
        summary_word_count = int(summary_word_count_override)

    if section_key == "executive_summary":
        requester_counts = Counter(report.get("metrics", {}).get("tickets_requested_by_reporter", {}))
        text = summarizer.summarize_executive(summary_word_count, report.get("member_summaries", {}), requester_counts)
        report["executive_summary"] = clean_executive_summary(text, report.get("date_range_pretty", ""))
        return "Regenerated executive summary."

    if section_key == "individual_summaries":
        refreshed = 0
        for member_id in report.get("member_order", list(report.get("member_summaries", {}).keys())):
            data = report.get("member_summaries", {}).get(member_id, {})
            tickets = data.get("tickets", [])
            member_name = data.get("member_name", member_id)
            text = summarizer.summarize_individual(member_name, summary_word_count, tickets)
            data["summary"] = sanitize_summary_text(text, report.get("date_range_pretty", ""))
            refreshed += 1
        return f"Regenerated individual summaries for {refreshed} team members."

    refreshed = 0
    for row in report.get("detailed_ticket_rows", []):
        ticket = {
            "key": row.get("jira_id", ""),
            "summary": row.get("jira_title", ""),
            "description": row.get("jira_description", ""),
            "status": row.get("current_status", ""),
        }
        worklog_seed = row.get("worklog_summary_200", "")
        summary, theme = summarizer.summarize_ticket_worklog_details(
            row.get("person", "Unknown"),
            ticket,
            [worklog_seed] if worklog_seed else [],
        )
        row["worklog_summary_200"] = summary
        row["ticket_theme"] = theme
        refreshed += 1
    return f"Regenerated detailed ticket rows for {refreshed} tickets."
