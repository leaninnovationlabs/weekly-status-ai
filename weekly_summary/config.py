import os
from pathlib import Path
from typing import Any, Dict

import yaml

from .exceptions import ConfigError
from .output import EMAIL_SECTION_KEYS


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


def load_config(path: str) -> Dict[str, Any]:
    config_path = Path(path).resolve()
    with open(path, "r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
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
    jira["ignore_issue_keys"] = [str(item).strip() for item in jira.get("ignore_issue_keys", []) if str(item).strip()]

    output_order = jira.get("team_member_output_order", [])
    if output_order:
        team_id_set = set(team_ids)
        ordered = [str(item).strip() for item in output_order if str(item).strip() and str(item).strip() in team_id_set]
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
    llm["request_timeout_seconds"] = float(llm.get("request_timeout_seconds", 60))
    llm["retry_max_attempts"] = int(llm.get("retry_max_attempts", 4))
    llm["retry_initial_delay_seconds"] = float(llm.get("retry_initial_delay_seconds", 1.0))
    llm["retry_backoff_multiplier"] = float(llm.get("retry_backoff_multiplier", 2.0))
    llm["retry_max_delay_seconds"] = float(llm.get("retry_max_delay_seconds", 30.0))
    llm["retry_jitter_ratio"] = float(llm.get("retry_jitter_ratio", 0.1))
    llm["throttle_requests_per_minute"] = float(llm.get("throttle_requests_per_minute", 0.0))
    llm["throttle_min_interval_seconds"] = float(llm.get("throttle_min_interval_seconds", 0.0))

    prompts = cfg.get("prompts", {})
    prompt_dir = Path(prompts.get("dir", "./prompts"))
    if not prompt_dir.is_absolute():
        prompt_dir = (config_path.parent / prompt_dir).resolve()
    prompts["dir"] = str(prompt_dir)
    prompts["individual_system"] = prompts.get("individual_system", "individual_system.j2")
    prompts["individual_user"] = prompts.get("individual_user", "individual_user.j2")
    prompts["executive_system"] = prompts.get("executive_system", "executive_system.j2")
    prompts["executive_user"] = prompts.get("executive_user", "executive_user.j2")
    prompts["ticket_worklog_system"] = prompts.get("ticket_worklog_system", "ticket_worklog_system.j2")
    prompts["ticket_worklog_user"] = prompts.get("ticket_worklog_user", "ticket_worklog_user.j2")
    cfg["prompts"] = prompts

    report = cfg.get("report", {})
    output_dir = Path(report.get("output_dir", "./output"))
    if not output_dir.is_absolute():
        output_dir = (config_path.parent / output_dir).resolve()
    report["output_dir"] = str(output_dir)

    sqlite_db_path = Path(report.get("sqlite_db_path", str(output_dir / "runs.db")))
    if not sqlite_db_path.is_absolute():
        sqlite_db_path = (config_path.parent / sqlite_db_path).resolve()
    report["sqlite_db_path"] = str(sqlite_db_path)
    report["reuse_weekly_jira_snapshots"] = bool(report.get("reuse_weekly_jira_snapshots", True))
    email_sections = report.get("email_sections")
    if email_sections is None:
        report["email_sections"] = []
    else:
        normalized_sections = [str(item).strip() for item in email_sections if str(item).strip()]
        invalid_sections = [item for item in normalized_sections if item not in EMAIL_SECTION_KEYS]
        if invalid_sections:
            raise ConfigError(
                "report.email_sections contains unsupported values: "
                + ", ".join(invalid_sections)
                + ". Supported values: "
                + ", ".join(sorted(EMAIL_SECTION_KEYS))
            )
        report["email_sections"] = normalized_sections
    cfg["report"] = report

    databricks = cfg.get("databricks", {})
    databricks["enabled"] = bool(databricks.get("enabled", False))
    databricks["runs_table"] = str(databricks.get("runs_table", "weekly_summary_runs")).strip()
    databricks["api_logs_table"] = str(databricks.get("api_logs_table", "weekly_summary_api_logs")).strip()
    if databricks["enabled"]:
        required = ["host", "http_path", "token", "catalog", "schema"]
        missing = [f"databricks.{key}" for key in required if not str(databricks.get(key, "")).strip()]
        if missing:
            raise ConfigError(
                "When databricks.enabled=true, the following settings are required: " + ", ".join(missing)
            )
    cfg["databricks"] = databricks

    return cfg
