import datetime as dt
import json
from typing import Any, Dict, List

API_RESPONSE_LOGS: List[Dict[str, str]] = []


def clear_api_logs() -> None:
    API_RESPONSE_LOGS.clear()


def get_api_logs() -> List[Dict[str, str]]:
    return list(API_RESPONSE_LOGS)


def log_api_response(prefix: str, payload: Any, enabled: bool, max_chars: int = 4000) -> None:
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
