"""PC simulator (DEV / UAT): the key-protected door for GenieGuard and the fake bot on a test PC, and the manager's
key and clean-up buttons. See genie_ai/sim/pc.py."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response

from genie_ai.api.deps import User, current_user
from genie_ai.sim import pc

door = APIRouter(prefix="/sim-pc", tags=["pc simulator"])  # no console sign-in: the simulator key instead
router = APIRouter(prefix="/sim-pc/admin", tags=["pc simulator"])  # console (managers)


def _key(x_genie_sim_key: str | None = Header(default=None)) -> None:
    if not pc.check_key(x_genie_sim_key):
        raise HTTPException(401, "simulator key missing, wrong or expired – create one in Admin → Pilot control "
                                 "(DEV / UAT only)")


@door.get("/hello", dependencies=[Depends(_key)])
def hello() -> dict:
    return pc.hello()


@door.get("/object", dependencies=[Depends(_key)])
def get_object(key: str = Query(..., max_length=300)) -> Response:
    try:
        body = pc.get(key)
    except pc.SimPcError as e:
        raise HTTPException(403, str(e)) from e
    if body is None:
        return Response(status_code=404)
    return Response(body, media_type="application/octet-stream")


@door.put("/object", dependencies=[Depends(_key)])
async def put_object(request: Request, key: str = Query(..., max_length=300)) -> dict:
    body = await request.body()
    try:
        return {"ok": True, "kind": pc.put(key, body)}
    except pc.SimPcError as e:
        raise HTTPException(400, str(e)) from e


@door.put("/bot-log", dependencies=[Depends(_key)])
async def put_bot_log(request: Request, bot: str = Query(..., max_length=60), task: str = Query(..., max_length=120),
                      user: str = Query(..., max_length=10), started: str = Query(..., max_length=40)) -> dict:
    try:
        return {"ok": True, "key": pc.put_bot_log(bot, task, user, started, await request.body())}
    except pc.SimPcError as e:
        raise HTTPException(400, str(e)) from e


@door.put("/wrapper-log", dependencies=[Depends(_key)])
async def put_wrapper_log(request: Request, bot: str = Query(..., max_length=60), user: str = Query(..., max_length=10),
                          name: str = Query(..., max_length=130)) -> dict:
    try:
        return {"ok": True, "key": pc.put_wrapper_log(bot, user, name, await request.body())}
    except pc.SimPcError as e:
        raise HTTPException(400, str(e)) from e


@door.get("/catalog", dependencies=[Depends(_key)])
def catalog() -> dict:
    return pc.catalog()


@door.post("/catalog/refresh", dependencies=[Depends(_key)])
def refresh_catalog() -> dict:
    try:
        return pc.refresh_catalog()
    except pc.SimPcError as e:
        raise HTTPException(400, str(e)) from e


@door.get("/users", dependencies=[Depends(_key)])
def users() -> dict:
    return {"users": pc.users()}


@door.put("/users/{user}", dependencies=[Depends(_key)])
async def save_user(user: str, request: Request) -> dict:
    try:
        body = await request.json()
        return pc.save_user(user, str(body.get("name", "")), body.get("tasks", []), body.get("denied"))
    except (ValueError, AttributeError) as e:
        raise HTTPException(400, "send {name, tasks}") from e
    except pc.SimPcError as e:
        raise HTTPException(400, str(e)) from e


@door.delete("/users/{user}", dependencies=[Depends(_key)])
def remove_user(user: str) -> dict:
    try:
        pc.remove_user(user)
    except pc.SimPcError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@router.get("/key")
def key_status() -> dict:
    return pc.key_status()


@router.post("/key")
def create_key(user: User = Depends(current_user)) -> dict:
    try:
        return pc.create_key(user.id)
    except pc.SimPcError as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/key")
def revoke_key(user: User = Depends(current_user)) -> dict:
    pc.revoke_key(user.id)
    return {"ok": True}


@router.post("/cleanup")
def cleanup(user: User = Depends(current_user)) -> dict:
    return pc.cleanup(user.id)
