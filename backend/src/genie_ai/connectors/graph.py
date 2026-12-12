"""Microsoft Graph (app-only, client credentials): send mail from the shared mailbox and look up users.

Entra app permissions needed: Mail.Send (restricted to the sender mailbox with an application access policy)
and User.Read.All (only when directory_provider=graph).
"""

from __future__ import annotations

import threading
import time

import httpx

from genie_ai.config import get_settings
from genie_ai.connectors.http import make_client, safe_error
from genie_ai.contracts import IntegrationError

_lock = threading.Lock()
_token: tuple[str, float] | None = None  # (token, refresh_at)


def reset_token() -> None:
    global _token
    _token = None


def _get_token(client: httpx.Client) -> str:
    global _token
    s = get_settings()
    with _lock:
        if _token and time.time() < _token[1]:
            return _token[0]
        if not (s.graph_tenant_id and s.graph_client_id and s.graph_client_secret):
            raise IntegrationError("Microsoft Graph is not configured (tenant, client id, secret)")
        try:
            r = client.post(f"{s.graph_authority.rstrip('/')}/{s.graph_tenant_id}/oauth2/v2.0/token", data={
                "client_id": s.graph_client_id, "client_secret": s.graph_client_secret.get_secret_value(),
                "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials"})
        except httpx.HTTPError as e:
            raise IntegrationError(f"Entra token endpoint unreachable ({type(e).__name__})") from None
        if r.status_code != 200:
            raise safe_error("Entra token endpoint", r)
        body = r.json()
        ttl = int(body.get("expires_in", 3600))
        _token = (body["access_token"], time.time() + ttl - min(300, ttl // 5))
        return _token[0]


def _call(method: str, path: str, **kw) -> httpx.Response:
    s = get_settings()
    with make_client(s.graph_timeout_s) as c:
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {_get_token(c)}", **kw.pop("headers", {})}
            try:
                r = c.request(method, f"{s.graph_base_url.rstrip('/')}{path}", headers=headers, **kw)
            except httpx.HTTPError as e:
                raise IntegrationError(f"Microsoft Graph unreachable ({type(e).__name__})") from None
            if r.status_code == 401 and attempt == 0:
                reset_token()
                continue
            return r
    return r


def check_signin() -> None:
    """Get a fresh Entra token (readiness check). Raises IntegrationError on failure."""
    reset_token()
    with make_client(get_settings().graph_timeout_s) as c:
        _get_token(c)


def send_mail(to: list[str], subject: str, html: str) -> None:
    s = get_settings()
    if not s.graph_sender:
        raise IntegrationError("GENIE_GRAPH_SENDER (shared mailbox) is not set")
    r = _call("POST", f"/users/{s.graph_sender}/sendMail", json={
        "message": {"subject": subject, "body": {"contentType": "HTML", "content": html},
                    "toRecipients": [{"emailAddress": {"address": a}} for a in to]},
        "saveToSentItems": False})
    if r.status_code != 202:
        raise safe_error("Microsoft Graph sendMail", r)


def find_user(odata_filter: str) -> tuple[str, str] | None:
    r = _call("GET", "/users", params={"$filter": odata_filter, "$select": "mail,userPrincipalName,displayName",
                                       "$count": "true", "$top": "2"}, headers={"ConsistencyLevel": "eventual"})
    if r.status_code != 200:
        raise safe_error("Microsoft Graph users", r)
    users = r.json().get("value", [])
    if len(users) != 1:
        return None  # none or ambiguous – never guess a recipient
    u = users[0]
    return (u.get("mail") or u.get("userPrincipalName") or ""), u.get("displayName") or ""
