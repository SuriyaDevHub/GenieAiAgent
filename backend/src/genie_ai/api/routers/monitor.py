"""Run monitor (genie_ai.run_monitor): every bot run as GenieGuard reports it. User IDs for L2 and managers only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from genie_ai import run_monitor
from genie_ai.api.deps import User, current_user
from genie_ai.auth import RANK

router = APIRouter(tags=["monitor"])


def _l2(user: User) -> bool:
    return RANK.get(user.roles[0], 0) >= RANK["admin"]


@router.get("/monitor/live")
def live(user: User = Depends(current_user)) -> dict:
    return run_monitor.live(_l2(user))


@router.get("/monitor/bots")
def bots(days: int = 7, user: User = Depends(current_user)) -> dict:
    return run_monitor.bots(days, _l2(user))


@router.get("/monitor/users")
def users(days: int = 7, user: User = Depends(current_user)) -> dict:
    return run_monitor.users(days)


@router.get("/monitor/runs")
def runs(q: str = "", result: str = "", days: int = 7, limit: int = 200, bot: str = "", task: str = "", day: str = "",
         tz: str = "", hour: int | None = None, weekday: int | None = None, sim: bool = True,
         user: User = Depends(current_user)) -> dict:
    return run_monitor.history(q, result, days, limit, _l2(user), bot[:100], task[:150], day[:10], tz[:64], hour,
                               weekday, sim)


@router.get("/monitor/runs/{ref}")
def one(ref: str, user: User = Depends(current_user)) -> dict:
    out = run_monitor.run(ref[:64], _l2(user))
    if out is None:
        raise HTTPException(404, "Run not found")
    return out


@router.get("/monitor/trends")
def trends(days: int = 7, bot: str = "", task: str = "", user_id: str = "", sim: bool = True, tz: str = "",
           day: str = "", user: User = Depends(current_user)) -> dict:
    return run_monitor.trends(days, bot[:100], task[:150], user_id[:100], sim, tz[:64], _l2(user), day[:10])
