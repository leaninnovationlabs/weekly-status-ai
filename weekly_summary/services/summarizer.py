import json
from collections import Counter
from typing import Any, Dict, List, Tuple

from ..clients.llm_client import chat_completion
from ..prompts import PromptManager
from ..utils import limit_words


class LlmSummarizer:
    def __init__(self, llm_cfg: Dict[str, Any], prompt_manager: PromptManager):
        self.llm_cfg = llm_cfg
        self.prompt_manager = prompt_manager

    def summarize_individual(self, member_name: str, word_count: int, items: List[Dict[str, Any]]) -> str:
        if not items:
            return "No ticket activity found for this period."

        bullet_data = "\n".join(
            [
                f"- {it['key']}: {it['summary']} | Type={it['issue_type']} | Status={it['status']} | Epic={it['epic_key'] or 'None'} | Reporter={it['reporter']} | Notes={it['description'][:500]}"
                for it in items
            ]
        )
        system_prompt = self.prompt_manager.render("individual_system", {})
        user_prompt = self.prompt_manager.render(
            "individual_user",
            {
                "member_name": member_name,
                "word_count": word_count,
                "ticket_data": bullet_data,
            },
        )
        data = chat_completion(
            self.llm_cfg,
            system_prompt,
            user_prompt,
            log_prefix="LLM chat completion (individual) status=200",
        )
        return data["choices"][0]["message"]["content"].strip()

    def summarize_executive(
        self,
        word_count: int,
        member_summaries: Dict[str, Any],
        requester_counts: Counter,
    ) -> str:
        per_member_lines = []
        for member_id, data in member_summaries.items():
            per_member_lines.append(
                f"- {data['member_name']} ({member_id}): {data['ticket_count']} tickets | "
                f"Sample: {', '.join([t['key'] for t in data['tickets'][:5]]) or 'None'}"
            )
        requester_lines = [f"- {name}: {count}" for name, count in requester_counts.most_common(15)]

        system_prompt = self.prompt_manager.render("executive_system", {})
        user_prompt = self.prompt_manager.render(
            "executive_user",
            {
                "word_count": word_count,
                "per_member_stats": "\n".join(per_member_lines),
                "requester_counts": "\n".join(requester_lines),
            },
        )
        data = chat_completion(
            self.llm_cfg,
            system_prompt,
            user_prompt,
            log_prefix="LLM chat completion (executive) status=200",
        )
        return data["choices"][0]["message"]["content"].strip()

    def summarize_ticket_worklog_details(
        self,
        member_name: str,
        ticket: Dict[str, Any],
        worklog_entries: List[str],
    ) -> Tuple[str, str]:
        worklog_blob = "\n".join([f"- {entry}" for entry in worklog_entries]) or "- No worklog comments available"

        system_prompt = self.prompt_manager.render("ticket_worklog_system", {})
        user_prompt = self.prompt_manager.render(
            "ticket_worklog_user",
            {
                "member_name": member_name,
                "ticket_key": ticket.get("key", ""),
                "ticket_summary": ticket.get("summary", ""),
                "ticket_description": ticket.get("description", ""),
                "ticket_status": ticket.get("status", ""),
                "worklog_blob": worklog_blob,
            },
        )
        data = chat_completion(
            self.llm_cfg,
            system_prompt,
            user_prompt,
            log_prefix="LLM chat completion (ticket details) status=200",
            response_format={"type": "json_object"},
        )

        content = data["choices"][0]["message"]["content"].strip()
        parsed = json.loads(content)
        summary = limit_words(str(parsed.get("worklog_summary", "")).strip(), 200)
        theme = limit_words(str(parsed.get("theme", "")).strip(), 12)
        return summary or "No worklog summary generated.", theme or "Theme unavailable"
