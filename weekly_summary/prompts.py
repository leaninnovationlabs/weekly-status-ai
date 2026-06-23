from pathlib import Path
from typing import Any, Dict

from jinja2 import Environment, StrictUndefined, TemplateError

from .exceptions import ConfigError


class PromptManager:
    def __init__(self, prompts_cfg: Dict[str, Any]):
        prompt_dir = Path(prompts_cfg.get("dir", "./prompts"))
        self.prompt_dir = prompt_dir
        self.template_files = {
            "individual_system": prompts_cfg.get("individual_system", "individual_system.j2"),
            "individual_user": prompts_cfg.get("individual_user", "individual_user.j2"),
            "executive_system": prompts_cfg.get("executive_system", "executive_system.j2"),
            "executive_user": prompts_cfg.get("executive_user", "executive_user.j2"),
            "ticket_worklog_system": prompts_cfg.get("ticket_worklog_system", "ticket_worklog_system.j2"),
            "ticket_worklog_user": prompts_cfg.get("ticket_worklog_user", "ticket_worklog_user.j2"),
        }
        self.env = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True, lstrip_blocks=True)

    def render(self, template_key: str, context: Dict[str, Any]) -> str:
        template_path = self.prompt_dir / self.template_files[template_key]
        if not template_path.exists():
            raise ConfigError(f"Prompt template not found: {template_path}")

        source = template_path.read_text(encoding="utf-8")
        try:
            template = self.env.from_string(source)
            return template.render(**context).strip()
        except TemplateError as exc:
            raise ConfigError(f"Failed to render prompt template {template_path}: {exc}") from exc
