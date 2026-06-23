import datetime as dt
import csv
import json
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from .api_logging import get_api_logs
from .utils import escape_md_cell

EMAIL_SECTION_KEYS = {
    "executive_summary",
    "metrics",
    "status_changes",
    "strategic_initiatives",
    "individual_summaries",
    "appendix",
    "detailed_ticket_worklog",
}


def create_run_output_dir(base_output_dir: Path, run_id: str) -> Path:
    run_output_dir = base_output_dir / run_id
    run_output_dir.mkdir(parents=True, exist_ok=True)
    return run_output_dir


def write_api_response_csvs(output_dir: Path, api_logs: List[Dict[str, str]]) -> Tuple[Path, Path]:
    jira_csv = output_dir / "jira_api_responses.csv"
    llm_csv = output_dir / "llm_api_responses.csv"

    jira_rows = [row for row in api_logs if row.get("source") == "jira"]
    llm_rows = [row for row in api_logs if row.get("source") == "llm"]

    for path, rows in [(jira_csv, jira_rows), (llm_csv, llm_rows)]:
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["timestamp", "source", "prefix", "payload"])
            writer.writeheader()
            writer.writerows(rows)

    return jira_csv, llm_csv


def _write_bar_chart_png(data: Dict[str, int], title: str, x_label: str, y_label: str, output_path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    labels = list(data.keys())
    values = list(data.values())

    fig_width = max(8, min(24, int(len(labels) * 0.9) + 4))
    fig, axis = plt.subplots(figsize=(fig_width, 6))

    if values:
        bars = axis.bar(labels, values, color="#2563eb")
        for bar, value in zip(bars, values):
            axis.text(bar.get_x() + bar.get_width() / 2, value + 0.1, str(value), ha="center", va="bottom", fontsize=9)
    else:
        axis.text(0.5, 0.5, "No data", ha="center", va="center", transform=axis.transAxes, fontsize=12)

    axis.set_title(title)
    axis.set_xlabel(x_label)
    axis.set_ylabel(y_label)
    axis.grid(axis="y", linestyle="--", alpha=0.3)
    plt.xticks(rotation=35, ha="right")
    plt.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def render_markdown(report: Dict, included_sections: Optional[Set[str]] = None) -> str:
    lines: List[str] = []

    def include(section_key: str) -> bool:
        return included_sections is None or section_key in included_sections

    lines.append(f"# Data Team Update ({report.get('date_range_pretty', '')})")
    if include("executive_summary"):
        lines.append("")
        lines.append("## Executive Summary")
        lines.append("")
        lines.append(report.get("executive_summary", ""))

    include_metrics = include("metrics")
    include_status_changes = include("status_changes")
    include_strategic = include("strategic_initiatives")
    if include_metrics or include_status_changes or include_strategic:
        lines.append("")
        lines.append("## Metrics")

    if include_metrics:
        lines.append("")
        lines.append("### Tickets worked by team member")
        lines.append("![Tickets Worked by Team Member](./tickets_worked_by_member.png)")
        lines.append("")
        lines.append("### Non Data Team Requested Tickets")
        lines.append("![Non Data Team Requested Tickets](./external_requested_tickets.png)")
        lines.append("")
        lines.append("### Internal requested tickets")
        lines.append("![Internal Requested Tickets](./internal_requested_tickets.png)")

    if include_status_changes:
        status_changes = report.get("status_changes", {})
        lines.append("")
        lines.append("### Week-over-Week Status Changes")
        prev_week = status_changes.get("previous_week", {})
        lines.append(
            f"Compared against prior week: {prev_week.get('start', 'N/A')} to {prev_week.get('end', 'N/A')}"
        )
        lines.append(f"- Compared issues: {status_changes.get('compared_issue_count', 0)}")
        lines.append(f"- Status changes detected: {status_changes.get('changed_status_count', 0)}")
        lines.append(f"- Moved to Done: {status_changes.get('moved_to_done_count', 0)}")

        lines.append("")
        lines.append("#### Transition Counts")
        transition_counts = status_changes.get("transition_counts", {})
        if not transition_counts:
            lines.append("- None")
        else:
            for transition_name, count in transition_counts.items():
                lines.append(f"- {transition_name}: {count}")

        lines.append("")
        lines.append("#### Moved to Done")
        moved_to_done = status_changes.get("moved_to_done_issues", [])
        if not moved_to_done:
            lines.append("- None")
        else:
            for item in moved_to_done:
                lines.append(
                    f"- {item.get('key', '')}: {item.get('summary', '')} "
                    f"[{item.get('from_status', 'Unknown')} -> {item.get('to_status', 'Unknown')}] "
                    f"(Assignee: {item.get('assignee', 'Unassigned')})"
                )

        lines.append("")
        lines.append("#### All Status Changes")
        changed_issues = status_changes.get("changed_issues", [])
        if not changed_issues:
            lines.append("- None")
        else:
            for item in changed_issues:
                lines.append(
                    f"- {item.get('key', '')}: {item.get('summary', '')} "
                    f"[{item.get('from_status', 'Unknown')} -> {item.get('to_status', 'Unknown')}]"
                )

        lines.append("")
        lines.append("#### Currently Done")
        currently_done = status_changes.get("currently_done_issues", [])
        if not currently_done:
            lines.append("- None")
        else:
            for item in currently_done:
                lines.append(
                    f"- {item.get('key', '')}: {item.get('summary', '')} "
                    f"[{item.get('status', 'Unknown')}] (Assignee: {item.get('assignee', 'Unassigned')})"
                )

    strategic = report.get("strategic_initiatives", {})
    if include_strategic:
        lines.append("")
        lines.append("### Strategic Initiatives / Internally Sourced Tickets")

        parent_epics = strategic.get("parent_epics", [])
        parent_issues = strategic.get("parent_issues", [])
        standalone_issues = strategic.get("standalone_issues", [])

        lines.append("")
        lines.append("#### Parent Epics")
        if not parent_epics:
            lines.append("- None")
        else:
            for epic in parent_epics:
                epic_title = epic.get("epic_summary") or "No title"
                lines.append(f"- {epic.get('epic_key', '')}: {epic_title}")
                for item in epic.get("issues", []):
                    lines.append(f"  - {item.get('key', '')}: {item.get('summary', '')} [{item.get('status', '')}]")

        lines.append("")
        lines.append("#### Parent Issues (for subtasks)")
        if not parent_issues:
            lines.append("- None")
        else:
            for parent in parent_issues:
                parent_title = parent.get("parent_summary") or "No title"
                lines.append(f"- {parent.get('parent_key', '')}: {parent_title}")
                for item in parent.get("subtasks", []):
                    lines.append(f"  - {item.get('key', '')}: {item.get('summary', '')} [{item.get('status', '')}]")

        lines.append("")
        lines.append("#### Standalone Issues")
        if not standalone_issues:
            lines.append("- None")
        else:
            for item in standalone_issues:
                lines.append(f"- {item.get('key', '')}: {item.get('summary', '')} [{item.get('status', '')}]")

    if include("individual_summaries"):
        lines.append("")
        lines.append("## Individual Weekly Summaries")
        for member_id in report.get("member_order", list(report["member_summaries"].keys())):
            data = report["member_summaries"][member_id]
            lines.append("")
            lines.append(f"### {data['member_name']} ({member_id})")
            lines.append("")
            lines.append(data["summary"])

    if include("appendix"):
        lines.append("")
        lines.append("## Appendix")
        for member_id in report.get("member_order", list(report["member_summaries"].keys())):
            data = report["member_summaries"][member_id]
            lines.append("")
            lines.append(f"### {data['member_name']} ({member_id})")
            lines.append("")
            lines.append("| Jira ID | Title | Summary |")
            lines.append("|---|---|---|")
            if not data["tickets"]:
                lines.append("| - | No tickets | - |")
                continue
            for ticket in data["tickets"]:
                key = escape_md_cell(ticket.get("key", ""))
                title = escape_md_cell(ticket.get("summary", ""))
                summary = escape_md_cell((ticket.get("description", "") or ticket.get("summary", ""))[:280])
                lines.append(f"| {key} | {title} | {summary} |")

    if include("detailed_ticket_worklog"):
        lines.append("")
        lines.append("## Detailed Ticket Worklog Table")
        lines.append("")
        lines.append("| Person | Ticket Jira ID | Jira Title | Jira Description | 200 Word Worklog Summary | Current Status | Ticket Theme |")
        lines.append("|---|---|---|---|---|---|---|")
        for row in report.get("detailed_ticket_rows", []):
            lines.append(
                "| "
                + " | ".join(
                    [
                        escape_md_cell(row.get("person", "")),
                        escape_md_cell(row.get("jira_id", "")),
                        escape_md_cell(row.get("jira_title", "")),
                        escape_md_cell(row.get("jira_description", "")),
                        escape_md_cell(row.get("worklog_summary_200", "")),
                        escape_md_cell(row.get("current_status", "")),
                        escape_md_cell(row.get("ticket_theme", "")),
                    ]
                )
                + " |"
            )

    lines.append("")
    return "\n".join(lines)


def write_outputs(report: Dict, output_dir: Path, api_logs: List[Dict[str, str]] = None) -> Tuple[Path, Path, Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    if api_logs is None:
        api_logs = get_api_logs()

    json_path = output_dir / "weekly_summary.json"
    with json_path.open("w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)

    md_path = output_dir / "weekly_summary.md"
    member_chart_path = output_dir / "tickets_worked_by_member.png"
    external_requester_chart_path = output_dir / "external_requested_tickets.png"
    internal_requester_chart_path = output_dir / "internal_requested_tickets.png"

    member_chart_data = {
        f"{report['member_summaries'][member_id]['member_name']} ({member_id})": count
        for member_id, count in report["metrics"]["tickets_worked_by_member"].items()
    }
    external_requester_chart_data = report["metrics"].get("external_requested_tickets", {})
    internal_requester_chart_data = report["metrics"].get("internal_requested_tickets", {})

    _write_bar_chart_png(
        member_chart_data,
        title="Tickets Worked by Team Member",
        x_label="Unique Tickets",
        y_label="Team Member",
        output_path=member_chart_path,
    )
    _write_bar_chart_png(
        external_requester_chart_data,
        title="Non Data Team Requested Tickets",
        x_label="Requester",
        y_label="Unique Tickets",
        output_path=external_requester_chart_path,
    )
    _write_bar_chart_png(
        internal_requester_chart_data,
        title="Internal Requested Tickets",
        x_label="Requester",
        y_label="Unique Tickets",
        output_path=internal_requester_chart_path,
    )

    with md_path.open("w", encoding="utf-8") as handle:
        handle.write(render_markdown(report))

    metadata_path = output_dir / "run_metadata.json"
    with metadata_path.open("w", encoding="utf-8") as handle:
        json.dump(
            {
                "generated_at": dt.datetime.utcnow().isoformat(),
                "output_dir": str(output_dir),
                "date_range": report.get("date_range", {}),
                "total_issues": report.get("total_issues", 0),
            },
            handle,
            indent=2,
        )

    jira_csv_path, llm_csv_path = write_api_response_csvs(output_dir, api_logs)
    return json_path, md_path, jira_csv_path, llm_csv_path
