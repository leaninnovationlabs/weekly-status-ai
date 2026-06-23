from typing import Any, Dict, List, Optional

import requests

from ..api_logging import log_api_response
from ..exceptions import ConfigError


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
        response = self.session.get(url, params=params, timeout=45)
        response.raise_for_status()
        payload = response.json()
        log_api_response(f"Jira GET {path} status={response.status_code}", payload, self.log_api_responses)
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
