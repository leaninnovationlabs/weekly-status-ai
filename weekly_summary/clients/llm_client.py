import datetime as dt
import random
import threading
import time
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Optional

import requests

from ..api_logging import log_api_response


RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
THROTTLE_LOCK = threading.Lock()
LAST_REQUEST_MONOTONIC: Optional[float] = None
THROTTLE_CONFIG_LOGGED = False


def _parse_retry_after_seconds(raw_value: Optional[str]) -> Optional[float]:
    if not raw_value:
        return None
    value = raw_value.strip()
    if not value:
        return None

    try:
        return max(0.0, float(value))
    except ValueError:
        pass

    try:
        retry_at = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None

    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=dt.timezone.utc)

    now = dt.datetime.now(dt.timezone.utc)
    return max(0.0, (retry_at - now).total_seconds())


def _compute_backoff_seconds(attempt: int, llm_cfg: Dict[str, Any], retry_after: Optional[str]) -> float:
    retry_after_seconds = _parse_retry_after_seconds(retry_after)
    if retry_after_seconds is not None:
        return min(retry_after_seconds, float(llm_cfg.get("retry_max_delay_seconds", 30.0)))

    initial = float(llm_cfg.get("retry_initial_delay_seconds", 1.0))
    multiplier = float(llm_cfg.get("retry_backoff_multiplier", 2.0))
    max_delay = float(llm_cfg.get("retry_max_delay_seconds", 30.0))
    jitter_ratio = float(llm_cfg.get("retry_jitter_ratio", 0.1))

    base_delay = min(initial * (multiplier ** max(0, attempt - 1)), max_delay)
    jitter = base_delay * jitter_ratio * random.random()
    return min(base_delay + jitter, max_delay)


def _compute_min_request_interval_seconds(llm_cfg: Dict[str, Any]) -> float:
    explicit_interval = float(llm_cfg.get("throttle_min_interval_seconds", 0.0))
    if explicit_interval > 0:
        return explicit_interval

    rpm = float(llm_cfg.get("throttle_requests_per_minute", 0.0))
    if rpm <= 0:
        return 0.0
    return 60.0 / rpm


def _throttle_before_request(llm_cfg: Dict[str, Any]) -> None:
    global LAST_REQUEST_MONOTONIC, THROTTLE_CONFIG_LOGGED

    min_interval_seconds = _compute_min_request_interval_seconds(llm_cfg)
    with THROTTLE_LOCK:
        if not THROTTLE_CONFIG_LOGGED:
            explicit_interval = float(llm_cfg.get("throttle_min_interval_seconds", 0.0))
            rpm = float(llm_cfg.get("throttle_requests_per_minute", 0.0))
            if explicit_interval > 0:
                print(
                    f"[LLM] Throttle enabled: minimum interval {min_interval_seconds:.2f}s (source=throttle_min_interval_seconds)"
                )
            elif rpm > 0:
                print(
                    f"[LLM] Throttle enabled: {rpm:.2f} requests/min (~{min_interval_seconds:.2f}s between requests)"
                )
            else:
                print("[LLM] Throttle disabled")
            THROTTLE_CONFIG_LOGGED = True

        if min_interval_seconds <= 0:
            return

        now = time.monotonic()
        if LAST_REQUEST_MONOTONIC is None:
            LAST_REQUEST_MONOTONIC = now
            return

        elapsed = now - LAST_REQUEST_MONOTONIC
        remaining = min_interval_seconds - elapsed
        if remaining > 0:
            print(f"[LLM] Throttling request for {remaining:.2f}s to stay under configured rate")
            time.sleep(remaining)

        LAST_REQUEST_MONOTONIC = time.monotonic()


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

    timeout_seconds = float(llm_cfg.get("request_timeout_seconds", 60))
    max_retries = int(llm_cfg.get("retry_max_attempts", 4))
    max_attempts = max(1, max_retries)

    last_exception: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        response: Optional[requests.Response] = None
        try:
            _throttle_before_request(llm_cfg)
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=timeout_seconds,
                verify=llm_cfg.get("ssl_verify", True),
            )
            if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_attempts:
                delay_seconds = _compute_backoff_seconds(attempt, llm_cfg, response.headers.get("Retry-After"))
                print(
                    f"[LLM] Request attempt {attempt}/{max_attempts} returned {response.status_code}; retrying in {delay_seconds:.2f}s"
                )
                time.sleep(delay_seconds)
                continue

            response.raise_for_status()
            data = response.json()
            log_api_response(log_prefix, data, llm_cfg.get("log_api_responses", False))
            return data
        except requests.RequestException as exc:
            last_exception = exc
            should_retry = attempt < max_attempts
            status_code = getattr(response, "status_code", None)
            if status_code is not None and status_code not in RETRYABLE_STATUS_CODES:
                raise
            if not should_retry:
                raise
            delay_seconds = _compute_backoff_seconds(
                attempt,
                llm_cfg,
                response.headers.get("Retry-After") if response is not None else None,
            )
            print(f"[LLM] Request attempt {attempt}/{max_attempts} failed ({exc}); retrying in {delay_seconds:.2f}s")
            time.sleep(delay_seconds)

    if last_exception is not None:
        raise last_exception
    raise RuntimeError("LLM request failed without a captured exception.")
