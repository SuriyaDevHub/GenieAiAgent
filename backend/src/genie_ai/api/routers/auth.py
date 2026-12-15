"""Login page API (GENIE_AUTH_MODE=login). /auth/info is public so the login page can show the environment."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from genie_ai import auth, secrets
from genie_ai.api.deps import User, current_user
from genie_ai.config import get_settings
from genie_ai.connectors import sso
from genie_ai.contracts import AuthFailed, IntegrationError
from genie_ai.db import audit, session_scope

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=256, repr=False)


@router.get("/info")
def info() -> dict:
    s = get_settings()
    return {"env": s.env, "version": s.app_version, "auth_mode": s.auth_mode}


def _denied(username: str, reason: str) -> None:
    with session_scope() as s:
        audit(s, username[:100], "auth.denied", "user", username[:100], reason=reason)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> dict:
    s = get_settings()
    if s.auth_mode != "login":
        raise HTTPException(400, "Login page is not used in this environment")
    if request.headers.get("X-Requested-With") != "genie":
        raise HTTPException(403, "Request blocked (missing X-Requested-With header)")
    username = body.username.strip()
    if auth.locked(username):
        raise HTTPException(429, f"Too many failed sign-ins. Try again in {s.login_lock_minutes} minutes.")
    try:
        user = sso.authenticate(username, body.password)
    except AuthFailed:
        auth.record_failure(username)
        _denied(username, "wrong credentials")
        raise HTTPException(401, "Wrong username or password") from None
    except IntegrationError as e:
        log.warning("sign-in service problem: %s", e)
        with session_scope() as db:  # feeds the "Sign-in (SSO)" row of Dependency Health
            audit(db, "system", "auth.sso_unavailable", "user", username[:100], error=type(e).__name__)
        raise HTTPException(503, f"Sign-in service unavailable: {e}") from None
    role = auth.role_for(user.authorities)
    if role is None:
        _denied(user.user_id, "no Genie AI group")
        raise HTTPException(403, "You don't have access to Genie AI. Ask for one of the Genie AI AD groups.")
    auth.clear_failures(username)
    _remember_email(user)
    token, su = auth.create_session(user.user_id, user.display_name, role)
    secrets.set_login_psid(user.user_id)  # DEV/UAT: Genie Auth passkeys are fetched with the signed-in user's PSID
    _reload_index_in_background()
    response.set_cookie(auth.COOKIE, token, max_age=int(s.session_hours * 3600), httponly=True,
                        secure=s.env != "dev", samesite="strict", path="/")
    return {"user_id": su.user_id, "display_name": su.display_name, "role": su.role, "expires_at": su.expires_at}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict:
    auth.end_session(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request, user: User = Depends(current_user)) -> dict:
    s = get_settings()
    if s.auth_mode == "login":
        su = auth.resolve_session(request.cookies.get(auth.COOKIE))
        name, role, expires = (su.display_name, su.role, su.expires_at) if su else (user.id, user.roles[0], None)
    else:  # dev / trusted_header: unchanged behaviour – full access
        name, role, expires = user.id, "manager", None
    return {"user_id": user.id, "display_name": name, "role": role, "auth_mode": s.auth_mode,
            "expires_at": expires, "env": s.env}


def _reload_index_in_background() -> None:
    """After a login the Genie Auth passkeys (S3 bucket, keys) may be known for the first time: retry the KB load."""
    import threading

    from genie_ai.kb.service import active_index, load_active_index

    if not active_index.loaded:
        threading.Thread(target=load_active_index, name="kb-reload", daemon=True).start()


def _remember_email(user) -> None:
    """The token's e-mail address: used for this user's e-mails instead of a directory lookup."""
    email = getattr(user, "email", "") or ""
    if not email:
        return
    from genie_ai.db import DirectoryEntry, session_scope, utcnow

    try:
        with session_scope() as s:
            s.merge(DirectoryEntry(user_id=user.user_id[:100], email=email[:255], display_name=user.display_name[:200],
                                   found=True, source="sso", fetched_at=utcnow()))
    except Exception as e:  # noqa: BLE001 – never block a sign-in for this
        log.warning("could not store the signed-in user's e-mail: %s", type(e).__name__)
