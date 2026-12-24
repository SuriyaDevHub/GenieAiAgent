"""Run monitor: every bot run GenieGuard reports (start, every few minutes, end) – live, per bot, per user, history.

Built on the run records in genie_ai.long_runs (one row per run ID). User IDs are shown to L2 and managers only;
viewers see counts. Records are kept RETENTION_DAYS (90) days.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, timedelta

from sqlalchemy import or_, select

from genie_ai.config import get_settings
from genie_ai.db import Incident, LongRun, Run, session_scope, utcnow
from genie_ai.intake.user_open import OPEN_STATES
from genie_ai.long_runs import ACTIVE, _dur, limits, limits_for, usual_minutes

log = logging.getLogger(__name__)

RESULTS = ("completed", "partial", "cancelled", "failed", "hung", "lost")
_FROM_STATE = {"FINISHED": "completed", "FAILED": "failed", "LOST": "lost"}  # rows from before the Run monitor


def _result(lr: LongRun) -> str:
    return lr.result or _FROM_STATE.get(lr.state, "")


def _rerun_of(s, lrs) -> dict[str, int]:
    """parent run ID → its incident: a rerun's record points at the failure it was a rerun for."""
    parents = {x.parent_run_id for x in lrs if x.parent_run_id}
    if not parents:
        return {}
    return dict(s.execute(select(Incident.run_id, Incident.id).where(Incident.run_id.in_(parents))).all())


def _rows(s, lrs, usual: dict, show_user: bool) -> list[dict]:
    lrs = list(lrs)
    parents = _rerun_of(s, lrs)
    return [{**_row(x, usual, show_user), "rerun_of": parents.get(x.parent_run_id or "")} for x in lrs]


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
        rows = _rows(s, s.scalars(
            select(LongRun).where(LongRun.state.in_(ACTIVE)).order_by(LongRun.first_seen.desc()).limit(300)), usual, show_user)
        # each running user's open problems with the same task: L2 sees at once that this run is the rerun
        open_by: dict[tuple, int] = {}
        if show_user:
            from genie_ai.db import Run as _Run
            users_running = {r["user_id"] for r in rows if r["user_id"]}
            if users_running:
                for inc_id, bot, task, uid in s.execute(
                        select(Incident.id, Incident.bot, Incident.task, _Run.user_id).join(_Run, _Run.run_id == Incident.run_id)
                        .where(_Run.user_id.in_(users_running), Incident.state.in_(OPEN_STATES))):
                    open_by.setdefault((uid, bot, task or ""), inc_id)
        for r in rows:
            r["open_incident"] = open_by.get((r["user_id"], r["bot"], r["task"] or ""))
    counts = {st: sum(1 for r in rows if r["state"] == st) for st in ACTIVE}
    return {"items": rows, "counts": counts, "limits": limits()["default"], "bots_open": bots_open(show_user)}


_OPEN_CACHE: dict = {"at": 0.0, "docs": []}


def _session_docs() -> list[dict]:
    """incidents/sessions/<user>.json – what each GenieGuard says is open on its PC (rewritten on every change and
    every 2 minutes; empty when GenieGuard closes). Read at most every 15 s; older than 10 minutes = gone."""
    import time

    if time.time() - _OPEN_CACHE["at"] < 15:
        return _OPEN_CACHE["docs"]
    from genie_ai.connectors.storage import get_store

    docs: list[dict] = []
    try:
        store = get_store(get_settings())
        fresh = utcnow() - timedelta(minutes=10)
        for o in store.list("incidents/sessions/")[:500]:
            mod = o.modified if o.modified.tzinfo else o.modified.replace(tzinfo=UTC)
            if not o.key.endswith(".json") or mod < fresh or o.size > 65536:
                continue
            try:
                d = json.loads(store.get(o.key))
            except (ValueError, OSError):
                continue
            if isinstance(d, dict) and isinstance(d.get("bots"), list):
                docs.append(d)
    except Exception as e:  # noqa: BLE001 – the strip is extra; Live works without it
        log.warning("bots open not read: %s", type(e).__name__)
    _OPEN_CACHE.update(at=time.time(), docs=docs)
    return docs


def bots_open(show_user: bool) -> dict:
    """Bot windows open on users' PCs: idle at their task list or running a task. L2: one row per window with the
    user; viewers: counts per bot only."""
    rows = []
    for d in _session_docs():
        for b in d["bots"][:20]:
            if not isinstance(b, dict):
                continue
            rows.append({"bot": str(b.get("bot", ""))[:80], "task": str(b.get("task", ""))[:120],
                         "window": b.get("window"), "state": str(b.get("state", ""))[:80],
                         "since": str(b.get("since", ""))[:40], "user_id": str(d.get("user_id", ""))[:20]})
    per_bot: dict[str, dict] = {}
    for r in rows:
        x = per_bot.setdefault(r["bot"], {"bot": r["bot"], "open": 0, "idle": 0})
        x["open"] += 1
        x["idle"] += 0 if r["task"] else 1
    if not show_user:
        return {"per_bot": sorted(per_bot.values(), key=lambda x: -x["open"]), "windows": []}
    return {"per_bot": sorted(per_bot.values(), key=lambda x: -x["open"]),
            "windows": sorted(rows, key=lambda r: (r["bot"], r["user_id"], r["window"] or 0))}


def _stats(rows: list[LongRun]) -> dict:
    done = [r.minutes_running or 0 for r in rows if r.state == "FINISHED"]
    n = len(rows)
    by = {k: sum(1 for r in rows if _result(r) == k) for k in RESULTS}
    finished = by["completed"] + by["partial"]
    ended = finished + by["failed"] + by["hung"] + by["lost"]  # cancelled by the user: not counted either way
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


def history(q: str, result: str, days: int, limit: int, show_user: bool, bot: str = "", task: str = "",
            day: str = "", tz: str = "", hour: int | None = None, weekday: int | None = None, sim: bool = True) -> dict:
    """Every run, newest first. bot / task / day / weekday + hour come from a click on an Overview chart."""
    from genie_ai.timezones import zone

    usual = usual_minutes()
    with session_scope() as s:
        stmt = select(LongRun).where(LongRun.first_seen >= _since(days))
        if bot:
            stmt = stmt.where(LongRun.bot == bot)
        if task:
            stmt = stmt.where(LongRun.task == task)
        if not sim:
            stmt = stmt.where(LongRun.simulated.is_(False))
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
        found = list(s.scalars(stmt.order_by(LongRun.first_seen.desc()).limit(5000 if (day or hour is not None) else max(1, min(limit, 500)))))
        if day or hour is not None or weekday is not None:
            z = zone(tz)

            def keep(r: LongRun) -> bool:
                t = r.first_seen.replace(tzinfo=r.first_seen.tzinfo or UTC).astimezone(z)
                return ((not day or t.date().isoformat() == day) and (hour is None or t.hour == hour)
                        and (weekday is None or t.weekday() == weekday))
            found = [r for r in found if keep(r)][:max(1, min(limit, 500))]
        rows = _rows(s, found, usual, show_user)
    return {"items": rows}


def run(run_id_or_id: str, show_user: bool) -> dict | None:
    with session_scope() as s:
        stmt = select(LongRun).where(LongRun.run_id == run_id_or_id)
        if run_id_or_id.isdigit():
            stmt = select(LongRun).where(LongRun.id == int(run_id_or_id))
        lr = s.scalar(stmt)
        if lr is None:
            return None
        out = _rows(s, [lr], usual_minutes(), show_user)[0]
        out["points"] = lr.points or []
        out["limits"] = limits_for(lr.bot, lr.task)
        out["processes"] = lr.processes or []
        return out


def _fmt(st: dict) -> dict:
    st["last_run"] = st["last_run"].isoformat() if st["last_run"] else None
    return st


# ── Overview charts ──────────────────────────────────────────────────────────────────────────────────
GROUP = {"completed": "ok", "partial": "part", "cancelled": "cancel", "failed": "bad", "hung": "bad", "lost": "lost"}
MAX_POINTS = 1500  # duration dots across all tasks


def _filtered(s, days: int, bot: str, task: str, user: str, sim: bool):
    stmt = select(LongRun).where(LongRun.first_seen >= _since(days))
    if bot:
        stmt = stmt.where(LongRun.bot == bot)
    if task:
        stmt = stmt.where(LongRun.task == task)
    if user:
        stmt = stmt.where(LongRun.user_id == user)
    if not sim:
        stmt = stmt.where(LongRun.simulated.is_(False))
    return list(s.scalars(stmt.order_by(LongRun.first_seen)))


def trends(days: int, bot: str, task: str, user: str, sim: bool, tz: str, show_user: bool, day: str = "") -> dict:
    """Everything the Overview tab draws, in the console's chosen time zone. Viewers: no user IDs, no user filter."""
    from genie_ai.timezones import zone

    z = zone(tz)
    if not show_user:
        user = ""
    with session_scope() as s:
        rows = _filtered(s, days, bot, task, user, sim)
        options = {"bots": sorted({b for b, in s.execute(select(LongRun.bot).distinct()) if b}),
                   "tasks": sorted({f"{b}|{t}" for b, t in s.execute(select(LongRun.bot, LongRun.task).distinct()) if b})}
        if show_user:
            options["users"] = sorted({u for u, in s.execute(select(LongRun.user_id).distinct()) if u})
        local = [(r, r.first_seen.replace(tzinfo=r.first_seen.tzinfo or UTC).astimezone(z)) for r in rows]

        # 1. runs per day, by result group
        per_day: dict[str, dict] = {}
        end = utcnow().astimezone(z).date()
        for i in range(max(1, min(days, 90)) - 1, -1, -1):
            d = (end - timedelta(days=i)).isoformat()
            per_day[d] = {"day": d, "ok": 0, "part": 0, "cancel": 0, "bad": 0, "lost": 0, "running": 0}
        for r, t in local:
            d = per_day.get(t.date().isoformat())
            if d is not None:
                d[GROUP.get(_result(r), "running")] += 1

        # 2. one day's timeline (default: the latest day with runs)
        days_with = sorted({t.date().isoformat() for _, t in local})
        pick = day if day in days_with else (days_with[-1] if days_with else end.isoformat())
        lanes: dict[str, list] = {}
        for r, t in local:
            if t.date().isoformat() != pick:
                continue
            lane = (r.user_id or "–") if show_user else f"{r.bot} · {r.task}"
            mins = max(r.minutes_running or 0, 0.2)
            lanes.setdefault(lane, []).append({
                "id": r.id, "start": round(t.hour * 60 + t.minute + t.second / 60, 1), "minutes": round(mins, 1),
                "label": f"{r.bot} · {r.task}" if show_user else "",
                "group": GROUP.get(_result(r), "running"), "result": _result(r) or r.state.lower(),
                "is_long": r.is_long is not False, "incident_id": r.incident_id, "link": _link(r)})
        timeline = {"day": pick, "days": days_with[-14:], "lane_kind": "user" if show_user else "bot · task",
                    "lanes": [{"lane": k, "runs": v} for k, v in sorted(lanes.items())]}

        # 3. how long each task takes (finished runs)
        by_task: dict[str, list] = {}
        for r, _t in local:
            if r.state == "FINISHED":
                by_task.setdefault(f"{r.bot} · {r.task}", []).append(r)
        dur = []
        budget = MAX_POINTS
        for k, rs in sorted(by_task.items(), key=lambda x: -len(x[1]))[:15]:
            xs = sorted(r.minutes_running or 0 for r in rs)
            med = xs[len(xs) // 2]
            p90 = xs[min(len(xs) - 1, int(len(xs) * 0.9))]
            pts = [{"id": r.id, "m": round(r.minutes_running or 0, 1), "slow": len(xs) >= 5 and (r.minutes_running or 0) >= p90,
                    "link": _link(r)} for r in rs[-max(10, budget // 15):]]
            budget -= len(pts)
            dur.append({"task": k, "runs": len(xs), "median": round(med, 1), "p90": round(p90, 1),
                        "max": round(xs[-1], 1), "points": pts})

        # 4. weekday × hour grid
        grid = [[{"runs": 0, "bad": 0} for _ in range(24)] for _ in range(7)]
        for r, t in local:
            c = grid[t.weekday()][t.hour]
            c["runs"] += 1
            c["bad"] += GROUP.get(_result(r)) == "bad"

        # 5. where it fails: failure rate per bot · task (ended runs)
        fail: dict[str, list[int]] = {}
        for r, _t in local:
            g = GROUP.get(_result(r))
            if g in ("ok", "part", "bad", "lost"):
                f = fail.setdefault(f"{r.bot} · {r.task}", [0, 0])
                f[0] += 1
                f[1] += g in ("bad", "lost")
        failing = sorted(({"task": k, "runs": n, "failed": b, "rate": round(100 * b / n)} for k, (n, b) in fail.items()),
                         key=lambda x: (-x["rate"], -x["failed"]))[:15]

        ended = [r for r, _ in local if r.state not in ACTIVE]
        okc = sum(1 for r in ended if GROUP.get(_result(r)) in ("ok", "part"))
        endc = sum(1 for r in ended if GROUP.get(_result(r)) in ("ok", "part", "bad", "lost"))
        fin = sorted(r.minutes_running or 0 for r in ended if r.state == "FINISHED")
        usual = usual_minutes()
        kpi = {"runs": len(rows), "success_pct": round(100 * okc / endc) if endc else None,
               "median": _dur(fin[len(fin) // 2]) if fin else "–", "long": sum(1 for r in rows if r.is_long is not False),
               "slower": sum(1 for r in rows if (u := usual.get((r.bot, r.task))) and (r.minutes_running or 0) > max(2 * u, u + 10)),
               "cancelled": sum(1 for r in rows if _result(r) == "cancelled")}
    return {"days": days, "tz": tz, "kpi": kpi, "per_day": list(per_day.values()), "timeline": timeline,
            "durations": dur, "grid": grid, "failing": failing, "options": options, "users_shown": show_user}


def _link(r: LongRun) -> str:
    if r.incident_id:
        return f"/incidents/{r.incident_id}"
    return f"/incidents/long-runs/{r.id}" if r.is_long is not False else f"/monitor/runs/{r.id}"


def runs_of_incident(inc: Incident, show_user: bool) -> list[dict]:
    """The failed run and every rerun after it (GenieGuard's parent_run_id), oldest first – shown on the incident."""
    with session_scope() as s:
        lrs = list(s.scalars(select(LongRun).where(or_(LongRun.run_id == inc.run_id, LongRun.parent_run_id == inc.run_id))
                             .order_by(LongRun.first_seen)))
        return _rows(s, lrs, usual_minutes(), show_user)
