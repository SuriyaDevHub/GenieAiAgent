"""Ticket SLA for Genie L2: picked up within 2 hours, closed or updated within 1 business day.

Targets live in the database (control setting "sla_targets") so a manager can change them without a restart.
"Picked up" = Jira assignee set, or status moved off "To do". "Updated" = a status change made in Jira
(the service never changes a ticket's status) or the ticket done. Business days are Monday–Friday in the team zone (India by default);
public holidays are not known to the service.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from genie_ai.db import ControlSetting, JiraTicket, audit, session_scope, utcnow

DEFAULTS = {"pickup_hours": 2.0, "update_business_days": 1, "at_risk_pct": 75}
KEY = "sla_targets"


def targets() -> dict:
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        v = dict(DEFAULTS)
        if row and isinstance(row.value, dict):
            v.update({k: row.value[k] for k in DEFAULTS if k in row.value})
    return v


def set_targets(values: dict, actor: str) -> dict:
    new = targets()
    for k, cast, lo, hi in (("pickup_hours", float, 0.25, 72), ("update_business_days", int, 1, 10),
                            ("at_risk_pct", int, 10, 95)):
        if k in values and values[k] is not None:
            v = cast(values[k])
            if not lo <= v <= hi:
                raise ValueError(f"{k} must be between {lo} and {hi}")
            new[k] = v
    with session_scope() as s:
        row = s.get(ControlSetting, KEY) or ControlSetting(key=KEY)
        old = dict(row.value or {})
        row.value, row.updated_by = new, actor
        s.merge(row)
        audit(s, actor, "sla.targets_changed", "control", KEY, old=old, new=new)
    return new


def add_business_days(start: datetime, days: int) -> datetime:
    """Business days in the team's zone (India by default): a ticket raised on Friday evening IST is due Monday."""
    from genie_ai import timezones

    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    return _add_business_days(start.astimezone(timezones.team_zone()), days).astimezone(UTC)


def _add_business_days(start: datetime, days: int) -> datetime:
    t = start
    while t.weekday() >= 5:  # raised at the weekend → the clock starts Monday 00:00
        t = (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    left = days
    while left > 0:
        t += timedelta(days=1)
        if t.weekday() < 5:
            left -= 1
    return t


def _aware(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    from datetime import UTC

    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _state(due: datetime, done: datetime | None, start: datetime, now: datetime, risk_pct: int) -> str:
    if done is not None:
        return "met" if done <= due else "breached"
    if now > due:
        return "breached"
    total = (due - start).total_seconds() or 1
    return "at_risk" if (now - start).total_seconds() / total * 100 >= risk_pct else "on_track"


def evaluate(t: JiraTicket, tg: dict, now: datetime | None = None) -> dict:
    now = now or utcnow()
    created = _aware(t.created_at)
    pick_due = created + timedelta(hours=float(tg["pickup_hours"]))
    upd_due = add_business_days(created, int(tg["update_business_days"]))
    picked = _aware(t.picked_at)
    updated = min([d for d in (_aware(t.status_changed_at), _aware(t.done_at)) if d], default=None)
    return {"key": t.key, "bot": t.bot, "task": t.task or "", "summary": t.summary, "status": t.status,
            "status_category": t.status_category, "assignee": t.assignee, "created_at": created.isoformat(),
            "picked_at": picked.isoformat() if picked else None,
            "updated_at": updated.isoformat() if updated else None,
            "done_at": _aware(t.done_at).isoformat() if t.done_at else None,
            "pickup": {"due": pick_due.isoformat(), "state": _state(pick_due, picked, created, now, tg["at_risk_pct"])},
            "update": {"due": upd_due.isoformat(), "state": _state(upd_due, updated, created, now, tg["at_risk_pct"])}}


def board(days: int = 30) -> dict:
    tg = targets()
    now = utcnow()
    with session_scope() as s:
        rows = s.scalars(select(JiraTicket).where(JiraTicket.created_by_service.is_(True),
                                                  JiraTicket.created_at >= now - timedelta(days=days))
                         .order_by(JiraTicket.created_at.desc())).all()
        items = [evaluate(t, tg, now) for t in rows]

    def count(which: str, state: str) -> int:
        return sum(1 for i in items if i[which]["state"] == state)

    def pct(which: str) -> float | None:
        closed = [i for i in items if i[which]["state"] in ("met", "breached")]
        return round(sum(i[which]["state"] == "met" for i in closed) / len(closed) * 100, 1) if closed else None

    open_items = [i for i in items if i["status_category"] != "done"]
    return {"targets": tg, "days": days, "tickets": items,
            "summary": {"total": len(items), "open": len(open_items),
                        "at_risk": sum(1 for i in open_items if "at_risk" in (i["pickup"]["state"], i["update"]["state"])),
                        "breached": sum(1 for i in items if "breached" in (i["pickup"]["state"], i["update"]["state"])),
                        "pickup_met_pct": pct("pickup"), "update_met_pct": pct("update"),
                        "awaiting_pickup": count("pickup", "on_track") + count("pickup", "at_risk")}}
