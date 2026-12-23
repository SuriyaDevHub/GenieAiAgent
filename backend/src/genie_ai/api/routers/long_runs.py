"""Long runs (L2): bots busy for a long time without logging – see genie_ai.long_runs."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import or_, select

from genie_ai import long_runs
from genie_ai.api.deps import User, current_user
from genie_ai.db import LongRun, session_scope

router = APIRouter(tags=["long-runs"])


@router.get("/long-runs")
def list_long_runs(state: str = "active", q: str = "", limit: int = 100, user: User = Depends(current_user)) -> dict:
    with session_scope() as s:
        stmt = select(LongRun).where(long_runs.is_long_clause())  # long runs only – every run is on the Run monitor
        if state == "active":
            stmt = stmt.where(LongRun.state.in_(long_runs.ACTIVE))
        elif state in ("FINISHED", "FAILED", "LOST", "WATCHING", "QUIET"):
            stmt = stmt.where(LongRun.state == state)
        q = q.strip()
        if q:
            n = q.upper().removeprefix("LR-")
            conds = [LongRun.user_id == q, LongRun.bot.ilike(f"%{q}%"), LongRun.task.ilike(f"%{q}%"),
                     LongRun.run_id == q]
            if n.isdigit():
                conds.append(LongRun.id == int(n))
            stmt = stmt.where(or_(*conds))
        rows = [long_runs.summary(x) for x in s.scalars(stmt.order_by(LongRun.last_seen.desc()).limit(min(limit, 500)))]
        counts = {st: 0 for st in ("WATCHING", "QUIET", "LOST")}
        for st, in s.execute(select(LongRun.state).where(LongRun.state.in_(long_runs.ACTIVE), long_runs.is_long_clause())):
            if st in counts:
                counts[st] += 1
    return {"items": rows, "active": counts}


@router.get("/long-runs/limits")
def get_limits(user: User = Depends(current_user)) -> dict:
    return {**long_runs.limits(), "usual": long_runs.usual_times(), "bounds": long_runs.LIMITS}


class LimitsIn(BaseModel):
    default: dict | None = None
    tasks: dict | None = None


@router.put("/long-runs/limits")
def put_limits(body: LimitsIn, user: User = Depends(current_user)) -> dict:
    try:
        return long_runs.set_limits(body.model_dump(exclude_none=True), user.name)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/long-runs/{lr_id}")
def get_long_run(lr_id: int, user: User = Depends(current_user)) -> dict:
    with session_scope() as s:
        lr = s.get(LongRun, lr_id)
        if lr is None:
            raise HTTPException(404, "Long run not found")
        out = long_runs.summary(lr)
        out["points"] = lr.points or []
        out["limits"] = long_runs.limits_for(lr.bot, lr.task)
    return out
