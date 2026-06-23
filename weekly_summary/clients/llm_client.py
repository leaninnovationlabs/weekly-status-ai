from typing import Any, Dict, Optional

import requests

from ..api_logging import log_api_response


def chat_completion(
    llm_cfg: Dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    log_prefix: str,
    response_format: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    url = llm_cfg["base_url"].rstrip("/") + "/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {llm_cfg['api_key']}",
        "Content-Type": "application/json",
    }

    payload: Dict[str, Any] = {
        "model": llm_cfg["model"],
        "temperature": llm_cfg.get("temperature", 0.2),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if response_format:
        payload["response_format"] = response_format

    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=60,
        verify=llm_cfg.get("ssl_verify", True),
    )
    response.raise_for_status()
    data = response.json()
    log_api_response(log_prefix, data, llm_cfg.get("log_api_responses", False))
    return data
