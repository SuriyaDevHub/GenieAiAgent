"""Request dependencies: who is calling the console API.

dev            – X-Dev-User header or "dev.user" (developer laptops only; refused in UAT/PROD by safety_check).
login          – the console's login page (SSO password grant → AD groups → role); see genie_ai/auth.py.
                 Every request is also checked against the role permission table (authorize below).
trusted_header – IIS Windows Authentication signs the user in and the URL Rewrite rule copies {LOGON_USER} into
                 GENIE_AUTH_HEADER, overwriting anything the browser sent. Uvicorn listens on 127.0.0.1 only, so
                 the header can only come from IIS. Entra ID SSO replaces this before PROD (BUILD_PLAN U1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request

from genie_ai import auth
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
    if s.auth_mode == "login":  # session cookie from the login page (genie_ai/auth.py)
        su = auth.resolve_session(request.cookies.get(auth.COOKIE))
        if su is None:
            raise HTTPException(401, "Not signed in")
        return User(id=su.user_id, roles=(su.role,))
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


UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def authorize(request: Request, user: User = Depends(current_user)) -> User:
    """Applied to every console endpoint. In login mode: role permission check and a CSRF header check.
    The dev and trusted_header modes keep their existing behaviour (full access)."""
    if get_settings().auth_mode != "login":
        return user
    if request.method in UNSAFE and request.headers.get("X-Requested-With") != "genie":
        raise HTTPException(403, "Request blocked (missing X-Requested-With header)")
    path = request.url.path.removeprefix("/api/v1")
    if not auth.allowed(user.roles[0], request.method, path):
        raise HTTPException(403, f"Your role ({user.roles[0]}) cannot do this – needs "
                                 f"{auth.required_role(request.method, path)}")
    return user


def sees_user_ids(user: User) -> bool:
    """Employee numbers of bot users are shown to L2 (admin) and managers; viewers see them hidden."""
    return any(auth.RANK.get(r, -1) >= auth.RANK["admin"] for r in user.roles)
