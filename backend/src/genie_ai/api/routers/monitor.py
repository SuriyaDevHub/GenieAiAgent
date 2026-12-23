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
def runs(q: str = "", result: str = "", days: int = 7, limit: int = 200, user: User = Depends(current_user)) -> dict:
    return run_monitor.history(q, result, days, limit, _l2(user))


@router.get("/monitor/runs/{ref}")
def one(ref: str, user: User = Depends(current_user)) -> dict:
    out = run_monitor.run(ref[:64], _l2(user))
    if out is None:
        raise HTTPException(404, "Run not found")
    return out
