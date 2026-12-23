"""Run monitor: every bot run GenieGuard reports (start, every few minutes, end) – live, per bot, per user, history.

Built on the run records in genie_ai.long_runs (one row per run ID). User IDs are shown to L2 and managers only;
viewers see counts. Records are kept RETENTION_DAYS (90) days.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import or_, select

from genie_ai.db import Incident, LongRun, Run, session_scope, utcnow
from genie_ai.intake.user_open import OPEN_STATES
from genie_ai.long_runs import ACTIVE, _dur, limits, limits_for, usual_minutes

RESULTS = ("completed", "partial", "failed", "hung", "lost")
_FROM_STATE = {"FINISHED": "completed", "FAILED": "failed", "LOST": "lost"}  # rows from before the Run monitor


def _result(lr: LongRun) -> str:
    return lr.result or _FROM_STATE.get(lr.state, "")


def _row(lr: LongRun, usual: dict, show_user: bool) -> dict:
    u = usual.get((lr.bot, lr.task))
    return {"id": lr.id, "run_id": lr.run_id, "bot": lr.bot, "task": lr.task,
            "user_id": (lr.user_id if show_user else "hidden") if lr.user_id else "",
            "mode": lr.mode, "state": lr.state, "result": _result(lr), "is_long": lr.is_long is not False,
            "minutes": round(lr.minutes_running or 0, 1),
            "duration": _dur(lr.minutes_running) if (lr.minutes_running or 0) >= 1 else "under 1 min",
            "silent_minutes": round(lr.silent_minutes or 0, 1), "busy": lr.busy, "last_step": lr.last_step,
            "progress": lr.progress, "started_at": lr.started_at, "first_seen": lr.first_seen.isoformat(),
            "last_seen": lr.last_seen.isoformat(), "ended_at": lr.ended_at.isoformat() if lr.ended_at else None,
            "incident_id": lr.incident_id, "simulated": lr.simulated, "rerun": bool(lr.parent_run_id),
            "usual_minutes": round(u, 1) if u else None,
            "longer_than_usual": bool(u and (lr.minutes_running or 0) > max(2 * u, u + 10))}


def live(show_user: bool) -> dict:
    usual = usual_minutes()
    with session_scope() as s:
        rows = [_row(x, usual, show_user) for x in s.scalars(
            select(LongRun).where(LongRun.state.in_(ACTIVE)).order_by(LongRun.first_seen.desc()).limit(300))]
    counts = {st: sum(1 for r in rows if r["state"] == st) for st in ACTIVE}
    return {"items": rows, "counts": counts, "limits": limits()["default"]}


def _stats(rows: list[LongRun]) -> dict:
    done = [r.minutes_running or 0 for r in rows if r.state == "FINISHED"]
    n = len(rows)
    by = {k: sum(1 for r in rows if _result(r) == k) for k in RESULTS}
    finished = by["completed"] + by["partial"]
    ended = finished + by["failed"] + by["hung"] + by["lost"]
    done.sort()
    return {"runs": n, **by, "running": sum(1 for r in rows if r.state in ACTIVE),
            "long": sum(1 for r in rows if r.is_long is not False),
            "success_pct": round(100 * finished / ended) if ended else None,
            "usual": _dur(done[len(done) // 2]) if done else "–", "longest": _dur(done[-1]) if done else "–",
            "last_run": max((r.first_seen for r in rows), default=None)}


def _since(days: int):
    return utcnow() - timedelta(days=max(1, min(days, 90)))


def bots(days: int, show_user: bool) -> dict:
    """Per bot → per task (→ per user for L2): runs, results, success %, usual and longest time."""
    with session_scope() as s:
        rows = list(s.scalars(select(LongRun).where(LongRun.first_seen >= _since(days))))
        out: dict[str, dict] = {}
        for r in rows:
            b = out.setdefault(r.bot, {"bot": r.bot, "_rows": [], "tasks": {}})
            b["_rows"].append(r)
            t = b["tasks"].setdefault(r.task, {"task": r.task, "_rows": [], "users": {}})
            t["_rows"].append(r)
            if show_user:
                t["users"].setdefault(r.user_id or "–", []).append(r)
        result = []
        for b in sorted(out.values(), key=lambda x: x["bot"]):
            tasks = []
            for t in sorted(b["tasks"].values(), key=lambda x: x["task"]):
                users = [{"user_id": u, **_fmt(_stats(rs))} for u, rs in sorted(t["users"].items())]
                tasks.append({"task": t["task"], **_fmt(_stats(t["_rows"])), "users": users})
            result.append({"bot": b["bot"], **_fmt(_stats(b["_rows"])), "tasks": tasks})
    return {"days": days, "items": result, "users_shown": show_user}


def users(days: int) -> dict:
    """Per user → per bot task: the same figures, plus their open incidents (L2 only)."""
    with session_scope() as s:
        rows = list(s.scalars(select(LongRun).where(LongRun.first_seen >= _since(days))))
        by: dict[str, list[LongRun]] = {}
        for r in rows:
            by.setdefault(r.user_id or "–", []).append(r)
        open_inc: dict[str, int] = {}
        for uid, in s.execute(select(Run.user_id).join(Incident, Incident.run_id == Run.run_id).where(
                Incident.state.in_(OPEN_STATES))):
            open_inc[uid or "–"] = open_inc.get(uid or "–", 0) + 1
        out = []
        for uid, rs in sorted(by.items()):
            tasks: dict[tuple[str, str], list[LongRun]] = {}
            for r in rs:
                tasks.setdefault((r.bot, r.task), []).append(r)
            out.append({"user_id": uid, **_fmt(_stats(rs)), "open_incidents": open_inc.get(uid, 0),
                        "tasks": [{"bot": b, "task": t, **_fmt(_stats(x))} for (b, t), x in sorted(tasks.items())]})
    return {"days": days, "items": out}


def history(q: str, result: str, days: int, limit: int, show_user: bool) -> dict:
    usual = usual_minutes()
    with session_scope() as s:
        stmt = select(LongRun).where(LongRun.first_seen >= _since(days))
        if result == "running":
            stmt = stmt.where(LongRun.state.in_(ACTIVE))
        elif result == "long":
            stmt = stmt.where(or_(LongRun.is_long.is_(True), LongRun.is_long.is_(None)))
        elif result in RESULTS:
            stmt = stmt.where(LongRun.result == result)
        q = q.strip()
        if q:
            conds = [LongRun.bot.ilike(f"%{q}%"), LongRun.task.ilike(f"%{q}%"), LongRun.run_id == q]
            if show_user:
                conds.append(LongRun.user_id == q)
            stmt = stmt.where(or_(*conds))
        rows = [_row(x, usual, show_user) for x in s.scalars(stmt.order_by(LongRun.first_seen.desc())
                                                            .limit(max(1, min(limit, 500))))]
    return {"items": rows}


def run(run_id_or_id: str, show_user: bool) -> dict | None:
    with session_scope() as s:
        stmt = select(LongRun).where(LongRun.run_id == run_id_or_id)
        if run_id_or_id.isdigit():
            stmt = select(LongRun).where(LongRun.id == int(run_id_or_id))
        lr = s.scalar(stmt)
        if lr is None:
            return None
        out = _row(lr, usual_minutes(), show_user)
        out["points"] = lr.points or []
        out["limits"] = limits_for(lr.bot, lr.task)
        out["processes"] = lr.processes or []
        return out


def _fmt(st: dict) -> dict:
    st["last_run"] = st["last_run"].isoformat() if st["last_run"] else None
    return st
