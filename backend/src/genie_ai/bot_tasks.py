"""Bots and their tasks, discovered from the log folders and GenieGuard reports (nothing to configure)."""

from __future__ import annotations

from sqlalchemy import select

from genie_ai.config import Settings
from genie_ai.db import BotTask, session_scope, utcnow


def _get(s, bot: str, task: str) -> BotTask | None:
    return s.scalar(select(BotTask).where(BotTask.bot == bot, BotTask.task == task))


def touch(bot: str, task: str, *, count_run: bool = True) -> bool:
    """Record that this bot task was seen; returns whether it is enabled. Unknown tasks are added, enabled."""
    if not bot:
        return True
    task = task or ""
    with session_scope() as s:
        bt = _get(s, bot, task)
        if bt is None:
            bt = BotTask(bot=bot[:100], task=task[:150], enabled=True, runs=0)
            s.add(bt)
        bt.last_seen = utcnow()
        if count_run:
            bt.runs = (bt.runs or 0) + 1
        return bool(bt.enabled)


def is_enabled(bot: str, task: str) -> bool:
    with session_scope() as s:
        bt = _get(s, bot, task or "")
        return True if bt is None else bool(bt.enabled)


def markers_for(settings: Settings, bot: str, task: str) -> list[str]:
    """The task's own write-step messages, else the global GENIE_WRITE_STEP_MARKERS."""
    if bot:
        with session_scope() as s:
            bt = _get(s, bot, task or "")
            if bt is not None and bt.write_step_markers:
                return list(bt.write_step_markers)
    return list(settings.write_step_markers)
