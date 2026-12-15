"""Users page: who is signed in now, recent sign-in activity, and ending a session (manager only)."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select

from genie_ai import auth
from genie_ai.api.deps import User, current_user
from genie_ai.config import get_settings
from genie_ai.db import AuditLog, DirectoryEntry, UserSession, audit, session_scope, utcnow

router = APIRouter(prefix="/users", tags=["users"])

EVENT = {"auth.login": "signed in", "auth.logout": "signed out", "auth.denied": "refused",
         "auth.session_ended": "signed out by a manager",
         "auth.sso_unavailable": "sign-in service unavailable"}


@router.get("/sessions")
def sessions(request: Request, days: int = Query(7, ge=1, le=90)) -> dict:
    s = get_settings()
    now = utcnow()
    idle = timedelta(minutes=s.session_idle_minutes)
    my_hash = auth._hash(request.cookies.get(auth.COOKIE, "")) if request.cookies.get(auth.COOKIE) else ""
    with session_scope() as db:
        rows = db.scalars(select(UserSession).where(UserSession.revoked.is_(False))
                          .order_by(UserSession.last_seen.desc()).limit(500)).all()
        active = []
        for r in rows:
            last, exp = auth._aware(r.last_seen), auth._aware(r.expires_at)
            if now >= exp or now - last > idle:
                continue
            active.append({"id": r.id, "user_id": r.user_id, "display_name": r.display_name, "role": r.role,
                           "signed_in_at": auth._aware(r.created_at), "last_seen": last, "expires_at": exp,
                           "idle_ends_at": last + idle, "this_session": r.token_hash == my_hash})
        events = [{"at": a.at, "user_id": a.entity_id or a.actor, "event": EVENT.get(a.action, a.action),
                   "action": a.action, "role": (a.details or {}).get("role", ""),
                   "reason": (a.details or {}).get("reason", ""), "by": a.actor}
                  for a in db.scalars(select(AuditLog).where(AuditLog.action.in_(list(EVENT)),
                                                             AuditLog.at >= now - timedelta(days=days))
                                      .order_by(AuditLog.id.desc()).limit(200))]
        ids = {a["user_id"] for a in active} | {e["user_id"] for e in events}
        mails = {d.user_id: d.email for d in db.scalars(select(DirectoryEntry).where(
            DirectoryEntry.user_id.in_(ids), DirectoryEntry.found.is_(True)))} if ids else {}
    for row in active + events:
        row["email"] = mails.get(row["user_id"], "")
    users = {a["user_id"] for a in active}
    return {"auth_mode": s.auth_mode, "idle_minutes": s.session_idle_minutes, "session_hours": s.session_hours,
            "active": active, "active_users": len(users),
            "by_role": {r: len({a["user_id"] for a in active if a["role"] == r}) for r in auth.ROLES},
            "events": events}


@router.post("/sessions/{session_id}/end")
def end(session_id: int, request: Request, user: User = Depends(current_user)) -> dict:
    with session_scope() as db:
        r = db.get(UserSession, session_id)
        if r is None or r.revoked:
            raise HTTPException(404, "Session not found or already ended")
        if r.token_hash == auth._hash(request.cookies.get(auth.COOKIE, "")):
            raise HTTPException(400, "This is your own session – use Log out")
        r.revoked = True
        audit(db, user.id, "auth.session_ended", "user", r.user_id, session_id=session_id)
        return {"ended": session_id, "user_id": r.user_id}
