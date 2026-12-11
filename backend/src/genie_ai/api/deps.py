"""Request dependencies: who is calling the console API.

dev            – X-Dev-User header or "dev.user" (developer laptops only; refused in UAT/PROD by safety_check).
trusted_header – IIS Windows Authentication signs the user in and the URL Rewrite rule copies {LOGON_USER} into
                 GENIE_AUTH_HEADER, overwriting anything the browser sent. Uvicorn listens on 127.0.0.1 only, so
                 the header can only come from IIS. Entra ID SSO replaces this before PROD (BUILD_PLAN U1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from fastapi import Header, HTTPException, Request

from genie_ai.config import get_settings

_LOGIN_RE = re.compile(r"^[A-Za-z0-9._@\\-]{1,100}$")


@dataclass
class User:
    id: str
    roles: tuple[str, ...]


def _normalise(login: str) -> str:
    login = login.strip()
    if "\\" in login:  # DOMAIN\user -> user
        login = login.rsplit("\\", 1)[1]
    if "@" in login:  # user@corp.example -> user
        login = login.split("@", 1)[0]
    return login.lower()


def current_user(request: Request, x_dev_user: str | None = Header(default=None)) -> User:
    s = get_settings()
    if s.auth_mode == "dev":
        return User(id=(x_dev_user or "dev.user")[:100], roles=("admin",))
    raw = request.headers.get(s.auth_header, "")
    if not raw or not _LOGIN_RE.match(raw):
        raise HTTPException(401, "Not signed in")
    login = _normalise(raw)
    allowed = {u.lower() for u in s.auth_allowed_users}
    if not login or (allowed and login not in allowed):
        raise HTTPException(403, "Not allowed to use the Genie AI console")
    return User(id=login, roles=("admin",))
