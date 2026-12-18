"""Live demo (DEV / UAT, managers): plays three users' PCs against the real Genie Pulse – see genie_ai.sim.demo."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from genie_ai.api.deps import User, current_user
from genie_ai.sim import demo

router = APIRouter(tags=["demo"])


def _allowed() -> None:
    if not demo.allowed():
        raise HTTPException(403, "The live demo is available in DEV and UAT only")


def _run(fn, *args):
    _allowed()
    try:
        return fn(*args)
    except demo.DemoError as e:
        raise HTTPException(409, str(e)) from None
    except Exception as e:  # noqa: BLE001 – e.g. S3 not reachable: say so on the page
        from genie_ai.sim.guard import SimError

        if isinstance(e, SimError):
            raise HTTPException(409, str(e)) from None
        raise


@router.get("/demo")
def overview() -> dict:
    if not demo.allowed():
        return {"allowed": False}
    return demo.overview()


@router.get("/demo/acts/{act_id}")
def act(act_id: str) -> dict:
    _allowed()
    if act_id not in demo.BY_ACT:
        raise HTTPException(404, "Not found")
    return {"checks": demo.checklist(act_id)}


@router.post("/demo/acts/{act_id}/start")
def start(act_id: str, user: User = Depends(current_user)) -> dict:
    return _run(demo.start_act, act_id, user.id)


class ActionIn(BaseModel):
    action: str = Field(pattern="^(start|run_anyway|rerun|rerun_fail|ticket|close|dismiss)$")
    comments: str = Field("", max_length=500)
    urgency: str = Field("normal", pattern="^(normal|urgent)$")


@router.post("/demo/users/{pid}/action")
def action(pid: str, body: ActionIn) -> dict:
    return _run(demo.act_on, pid, body.action, body.comments, body.urgency)


@router.get("/demo/users/{pid}/journey")
def journey(pid: str) -> dict:
    _allowed()
    if pid not in demo.BY_PERSONA:
        raise HTTPException(404, "Not found")
    return {"user": demo.BY_PERSONA[pid], "steps": demo.journey(pid)}


@router.get("/demo/emails")
def emails() -> dict:
    _allowed()
    return {"items": demo.emails()}


@router.post("/demo/reset")
def reset(user: User = Depends(current_user)) -> dict:
    return _run(demo.reset, user.id)
