"""Jira (gojira) REST v2 client – transport and authentication only.

Ticket content, duplicate linking and status sync live in genie_ai/integrations/jira.py (core).
Contract (docs/CONNECTORS.md): JiraClient() raises IntegrationError when not configured; every method raises
IntegrationError with a safe message on failure.
"""

from __future__ import annotations

import httpx

from genie_ai.config import get_settings
from genie_ai.connectors.http import make_client, safe_error
from genie_ai.contracts import IntegrationError


class JiraClient:
    def __init__(self) -> None:
        s = self.s = get_settings()
        if not (s.jira_base_url and s.jira_project_key):
            raise IntegrationError("Jira is not configured (GENIE_JIRA_BASE_URL, GENIE_JIRA_PROJECT_KEY)")
        self.base = s.jira_base_url.rstrip("/") + "/rest/api/2"
        if s.jira_auth == "pat":
            if not s.jira_pat:
                raise IntegrationError("GENIE_JIRA_PAT is not set")
            self.auth_headers = {"Authorization": f"Bearer {s.jira_pat.get_secret_value()}"}
            self.auth = None
        else:
            if not (s.jira_username and s.jira_password):
                raise IntegrationError("Jira username / password are not set")
            self.auth_headers = {}
            self.auth = httpx.BasicAuth(s.jira_username, s.jira_password.get_secret_value())

    def _req(self, method: str, path: str, ok: tuple[int, ...] = (200,), **kw) -> httpx.Response:
        headers = {"Accept": "application/json", **self.auth_headers, **kw.pop("headers", {})}
        try:
            with make_client(self.s.jira_timeout_s) as c:
                r = c.request(method, self.base + path, headers=headers, auth=self.auth, **kw)
        except httpx.HTTPError as e:
            raise IntegrationError(f"Jira unreachable ({type(e).__name__})") from None
        if r.status_code not in ok:
            raise safe_error("Jira", r)
        return r

    def myself(self) -> dict:
        return self._req("GET", "/myself").json()

    def project(self) -> dict:
        return self._req("GET", f"/project/{self.s.jira_project_key}").json()

    def search(self, jql: str, fields: str = "status,resolution,assignee", limit: int = 50) -> list[dict]:
        return self._req("GET", "/search", params={"jql": jql, "fields": fields, "maxResults": limit}).json().get(
            "issues", [])

    def create(self, fields: dict) -> str:
        return self._req("POST", "/issue", ok=(200, 201), json={"fields": fields}).json()["key"]

    def comment(self, key: str, body: str) -> None:
        self._req("POST", f"/issue/{key}/comment", ok=(200, 201), json={"body": body})

    def add_watcher(self, key: str, username: str) -> None:
        self._req("POST", f"/issue/{key}/watchers", ok=(200, 204), json=username)

    def attach(self, key: str, filename: str, data: bytes) -> None:
        self._req("POST", f"/issue/{key}/attachments", headers={"X-Atlassian-Token": "no-check"},
                  files={"file": (filename, data, "text/plain")})
