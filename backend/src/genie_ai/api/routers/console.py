"""One small call for the console frame: KPI strip, menu counts, the bell and the System health card.

Everything here is a count or a status – no user IDs, no log text – so every signed-in role may read it.
"""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from genie_ai.api.deps import User, current_user
from genie_ai.config import get_settings
from genie_ai.db import (
    DependencyIncident,
    Incident,
    KnownIssue,
    Notification,
    Run,
    TicketRequest,
    session_scope,
    utcnow,
)
from genie_ai.intake.lifecycle import STATUS_BUCKETS, WAITING

router = APIRouter(tags=["console"])


def _aware(dt):
    from datetime import UTC

    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


@router.get("/console/summary")
def summary(user: User = Depends(current_user)) -> dict:
    s = get_settings()
    now = utcnow()
    with session_scope() as db:
        live = select(Incident).join(Run, Run.run_id == Incident.run_id).where(Run.origin != "replay")
        sub = live.subquery()
        by_state = dict(db.execute(select(sub.c.state, func.count()).group_by(sub.c.state)).all())
        needs_triage = db.scalar(select(func.count()).select_from(
            live.where(Incident.state == "DIAGNOSED", Incident.review_verdict == "").subquery())) or 0
        resolved = list(db.execute(select(Incident.created_at, Incident.closed_at, Incident.updated_at)
                                   .join(Run, Run.run_id == Incident.run_id)
                                   .where(Run.origin != "replay", Incident.state == "RESOLVED",
                                          Incident.updated_at >= now - timedelta(days=30))).all())
        times = [(_aware(c or u) - _aware(a)).total_seconds() / 3600 for a, c, u in resolved if (c or u) and a]
        resolved_24h = sum(1 for a, c, u in resolved if _aware(c or u) >= now - timedelta(hours=24))
        ki_to_confirm = db.scalar(select(func.count()).select_from(KnownIssue).where(KnownIssue.status == "proposed")) or 0
        tickets_pending = db.scalar(select(func.count()).select_from(TicketRequest)
                                    .where(TicketRequest.status.in_(["pending", "failed"]))) or 0
        mail_failed = db.scalar(select(func.count()).select_from(Notification)
                                .where(Notification.status == "failed", Notification.created_at >= now - timedelta(days=7))) or 0
        down = list(db.scalars(select(DependencyIncident.dependency_id).where(DependencyIncident.state == "OPEN")))
    n = lambda states: sum(by_state.get(x, 0) for x in states)  # noqa: E731
    open_ = n(STATUS_BUCKETS["open"])
    from genie_ai import pilot
    from genie_ai.kb import service

    idx = service.index_status
    health = [
        {"name": "Bot logs", "state": "ok" if s.intake_enabled else "off",
         "detail": "checked automatically" if s.intake_enabled else "fetched by hand (Log intake)"},
        {"name": "Knowledge base", "state": "ok" if idx.get("state") == "loaded" else "warn",
         "detail": f"v{idx.get('version')}" if idx.get("state") == "loaded" else (idx.get("reason") or "not built")},
        {"name": "AI", "state": "ok" if s.llm_provider != "none" else "off", "detail": s.llm_model if s.llm_provider != "none" else "off"},
        {"name": "Jira", "state": "ok" if s.jira_enabled else "off", "detail": "on" if s.jira_enabled else "off"},
        {"name": "Mail", "state": "warn" if mail_failed else ("ok" if s.notify_provider == "ews" else "off"),
         "detail": f"{mail_failed} failed" if mail_failed else s.notify_provider},
        {"name": "Systems", "state": "down" if down else "ok", "detail": f"{len(down)} down" if down else "all up"},
    ]
    from genie_ai import learning

    try:
        suggestions = learning.pending_count()
    except Exception:  # noqa: BLE001
        suggestions = 0
    bell = [x for x in [
        {"label": "Answers to check", "count": needs_triage, "to": "/incidents/review", "min": "admin"},
        {"label": "Advice did not fix it", "count": by_state.get("FIX_FAILED", 0), "to": "/incidents?status=open", "min": "admin"},
        {"label": "Tickets to raise", "count": tickets_pending, "to": "/incidents/review", "min": "admin"},
        {"label": "AI answers that worked – approve", "count": suggestions, "to": "/incidents/suggestions", "min": "admin"},
        {"label": "Known issues to confirm", "count": ki_to_confirm, "to": "/incidents/known", "min": "admin"},
        {"label": "Systems down", "count": len(down), "to": "/incidents/outages", "min": "viewer"},
        {"label": "E-mails failed (7 days)", "count": mail_failed, "to": "/incidents/notifications", "min": "admin"},
    ] if x["count"]]
    my_work = 0
    if {"admin", "manager"} & set(user.roles):
        try:
            from genie_ai import work as _work

            my_work = len(_work.items())
        except Exception:  # noqa: BLE001 – the frame must load even if one source fails
            my_work = 0
    return {
        "kpis": {"open": open_, "needs_triage": needs_triage, "in_progress": n(WAITING) + by_state.get("TICKET_RAISED", 0),
                 "resolved_24h": resolved_24h,
                 "avg_hours_to_resolve": round(sum(times) / len(times), 1) if times else None},
        "counts": {"incidents_open": open_, "known_to_confirm": ki_to_confirm, "ai_suggestions": suggestions, "tickets_pending": tickets_pending,
                   "my_work": my_work},
        "health": health, "bell": bell, "pilot_mode": pilot.get("pilot_mode"), "env": s.env,
    }


# ---------------------------------------------------------------- L2's My Work list

from pydantic import BaseModel  # noqa: E402

from genie_ai import work  # noqa: E402


class ClaimIn(BaseModel):
    key: str
    take_over: bool = False


@router.get("/work")
def my_work(user: User = Depends(current_user)) -> dict:
    return work.listing(user.id)


@router.post("/work/claim")
def work_claim(body: ClaimIn, user: User = Depends(current_user)) -> dict:
    from fastapi import HTTPException

    try:
        return work.claim(body.key, user.id, body.take_over)
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@router.post("/work/release")
def work_release(body: ClaimIn, user: User = Depends(current_user)) -> dict:
    return work.release(body.key, user.id)
