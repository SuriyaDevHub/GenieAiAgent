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
        if r.status_code == 400:
            raise IntegrationError(f"Jira returned HTTP 400: {_jira_detail(r)}")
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

    def search_page(self, jql: str, fields: str = "", start_at: int = 0, max_results: int = 50,
                    expand: str = "") -> dict:
        """One page of a JQL search: {"issues": [...], "total": n, "startAt": n}. Used for batched KB imports."""
        params: dict = {"jql": jql, "startAt": start_at, "maxResults": max_results}
        if fields:
            params["fields"] = fields
        if expand:
            params["expand"] = expand
        return self._req("GET", "/search", params=params).json()

    def issue_comments(self, key: str, start_at: int = 0, max_results: int = 100) -> dict:
        """One page of an issue's comments: {"comments": [...], "total": n}."""
        return self._req("GET", f"/issue/{key}/comment",
                         params={"startAt": start_at, "maxResults": max_results}).json()

    def create(self, fields: dict) -> str:
        return self._req("POST", "/issue", ok=(200, 201), json={"fields": fields}).json()["key"]

    def create_fields(self, issue_type: str) -> list[dict]:
        """Fields on the create screen of `issue_type` in the project: [{id, name, required, has_default}].

        Optional contract method (used by Test Jira connection). Jira DC 8.4+/9 and Cloud use the paged
        createmeta endpoints; older Server falls back to the expand form."""
        p = self.s.jira_project_key
        try:
            types = self._req("GET", f"/issue/createmeta/{p}/issuetypes", params={"maxResults": 100}).json()
            types = types.get("values", types.get("issueTypes", [])) if isinstance(types, dict) else types
            it = next((t for t in types if str(t.get("name", "")).lower() == issue_type.lower()), None)
            if it is None:
                raise IntegrationError(f"issue type '{issue_type}' is not available in project {p} "
                                       f"(available: {', '.join(str(t.get('name')) for t in types)[:300]})")
            got = self._req("GET", f"/issue/createmeta/{p}/issuetypes/{it['id']}", params={"maxResults": 200}).json()
            raw = got.get("values", got.get("fields", [])) if isinstance(got, dict) else got
            return [{"id": f.get("fieldId") or f.get("key"), "name": f.get("name", ""),
                     "required": bool(f.get("required")), "has_default": bool(f.get("hasDefaultValue"))} for f in raw]
        except IntegrationError as e:
            if "HTTP 404" not in str(e) and "not found" not in str(e):
                raise
        meta = self._req("GET", "/issue/createmeta", params={"projectKeys": p, "issuetypeNames": issue_type,
                                                             "expand": "projects.issuetypes.fields"}).json()
        its = [t for pr in meta.get("projects", []) for t in pr.get("issuetypes", [])]
        if not its:
            raise IntegrationError(f"issue type '{issue_type}' is not available in project {p}")
        return [{"id": fid, "name": f.get("name", ""), "required": bool(f.get("required")),
                 "has_default": bool(f.get("hasDefaultValue"))} for fid, f in its[0].get("fields", {}).items()]

    def comment(self, key: str, body: str) -> None:
        self._req("POST", f"/issue/{key}/comment", ok=(200, 201), json={"body": body})

    def update(self, key: str, fields: dict) -> None:
        """Edit fields of an issue (the service only rewrites its own description sections)."""
        self._req("PUT", f"/issue/{key}", ok=(200, 204), json={"fields": fields})

    def link(self, new_key: str, old_key: str, link_type: str = "Relates") -> None:
        """Link a follow-up ticket to the earlier one (Jira issue link, e.g. "relates to")."""
        self._req("POST", "/issueLink", ok=(200, 201), json={"type": {"name": link_type},
                                                             "inwardIssue": {"key": new_key}, "outwardIssue": {"key": old_key}})

    def add_watcher(self, key: str, username: str) -> None:
        self._req("POST", f"/issue/{key}/watchers", ok=(200, 204), json=username)

    def attach(self, key: str, filename: str, data: bytes) -> None:
        self._req("POST", f"/issue/{key}/attachments", headers={"X-Atlassian-Token": "no-check"},
                  files={"file": (filename, data, "text/plain")})


def _jira_detail(r: httpx.Response) -> str:
    """Jira's own reason for a 400 (field ids and messages, e.g. 'customfield_10008: Field cannot be set').

    Jira's messages name fields and rule violations; they are trimmed and never include our credentials."""
    try:
        body = r.json()
    except ValueError:
        return "request rejected (check field values)"
    parts = [str(m) for m in body.get("errorMessages") or []]
    parts += [f"{k}: {v}" for k, v in (body.get("errors") or {}).items()]
    text = " | ".join(" ".join(p.split()) for p in parts if p)
    return text[:600] or "request rejected (check field values)"
