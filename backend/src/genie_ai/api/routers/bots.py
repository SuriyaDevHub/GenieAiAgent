"""Bots & tasks: discovered from the log folders and GenieGuard reports; managers can switch a task off or give it
its own write-step messages."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from genie_ai.api.deps import User, current_user
from genie_ai.config import get_settings
from genie_ai.db import BotTask, Incident, audit, session_scope, utcnow

router = APIRouter(tags=["bots"])


class ProfileIn(BaseModel):
    values: dict | None = None  # None = back to the defaults
    sample: str | None = Field(None, max_length=4000)  # only for /test


@router.get("/bots/profiles")
def get_profiles() -> dict:
    from genie_ai import bot_profiles as bp

    return {"defaults": bp.DEFAULT, "fields": bp.FIELDS, "bots": bp.profiles()}


@router.put("/bots/profiles/{bot}")
def put_profile(bot: str, body: ProfileIn, user: User = Depends(current_user)) -> dict:
    from genie_ai import bot_profiles as bp

    try:
        return bp.save(bot, body.values, user.id)
    except (bp.ProfileError, ValueError) as e:
        raise HTTPException(400, str(e)) from e


@router.post("/bots/profiles/test")
def test_profile(body: ProfileIn) -> dict:
    from genie_ai import bot_profiles as bp

    try:
        return bp.test(body.values or {}, body.sample or "")
    except (bp.ProfileError, ValueError) as e:
        raise HTTPException(400, str(e)) from e


@router.get("/bots")
def list_bots(days: int = 30) -> dict:
    since = utcnow() - timedelta(days=max(1, min(days, 365)))
    with session_scope() as s:
        counts = {(b, t or ""): n for b, t, n in s.execute(
            select(Incident.bot, Incident.task, func.count(Incident.id)).where(Incident.created_at >= since)
            .group_by(Incident.bot, Incident.task)).all()}
        rows = s.scalars(select(BotTask).order_by(BotTask.bot, BotTask.task)).all()
        items = [{"id": b.id, "bot": b.bot, "task": b.task, "enabled": b.enabled,
                  "write_step_markers": b.write_step_markers, "notes": b.notes, "first_seen": b.first_seen,
                  "last_seen": b.last_seen, "runs": b.runs, "incidents": counts.get((b.bot, b.task), 0)}
                 for b in rows]
    s_ = get_settings()
    return {"items": items, "days": days, "default_write_step_markers": s_.write_step_markers,
            "log_prefix": s_.intake_log_prefix, "log_key_pattern": s_.log_key_pattern}


class BotTaskIn(BaseModel):
    enabled: bool | None = None
    write_step_markers: list[str] | None = Field(None, max_length=50)  # [] = use the global list
    notes: str | None = Field(None, max_length=500)


@router.put("/bots/{bot_task_id}")
def update_bot_task(bot_task_id: int, body: BotTaskIn, user: User = Depends(current_user)) -> dict:
    with session_scope() as s:
        b = s.get(BotTask, bot_task_id)
        if b is None:
            raise HTTPException(404, "Bot task not found")
        changes: dict = {}
        if body.enabled is not None and body.enabled != b.enabled:
            b.enabled = changes["enabled"] = body.enabled
        if body.write_step_markers is not None:
            markers = [m.strip()[:200] for m in body.write_step_markers if m.strip()] or None
            if markers != b.write_step_markers:
                b.write_step_markers = changes["write_step_markers"] = markers
        if body.notes is not None and body.notes != b.notes:
            b.notes = changes["notes"] = body.notes
        if changes:
            audit(s, user.id, "bot_task.updated", "bot_task", b.id, bot=b.bot, task=b.task, **changes)
        return {"id": b.id, "enabled": b.enabled, "write_step_markers": b.write_step_markers, "notes": b.notes}
