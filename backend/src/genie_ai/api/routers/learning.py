"""AI suggestions (proven AI answers waiting for L2) and the Genie exception glossary."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from genie_ai import learning
from genie_ai.api.deps import User, current_user

router = APIRouter(tags=["learning"])


def _bad(e: Exception) -> HTTPException:
    return HTTPException(400, str(e))


@router.get("/ai-suggestions")
def suggestions(status: str = "pending") -> dict:
    if status not in ("pending", "approved", "rejected", "all"):
        raise HTTPException(400, "unknown status")
    return learning.listing(status)


class ApproveIn(BaseModel):
    make_rule: bool = True
    rule_id: str = ""
    rule: dict | None = None
    add_kb: bool = True
    root_cause: str | None = Field(None, max_length=2000)
    resolution: str | None = Field(None, max_length=4000)
    note: str = Field("", max_length=1000)


@router.post("/ai-suggestions/{sid}/approve")
def approve(sid: int, body: ApproveIn, user: User = Depends(current_user)) -> dict:
    try:
        return learning.approve(sid, user.id, make_rule=body.make_rule, rule_id=body.rule_id, rule=body.rule,
                                add_kb=body.add_kb, root_cause=body.root_cause, resolution=body.resolution,
                                note=body.note)
    except learning.LearningError as e:
        raise _bad(e) from e


class RejectIn(BaseModel):
    note: str = Field("", max_length=1000)


@router.post("/ai-suggestions/{sid}/reject")
def reject(sid: int, body: RejectIn, user: User = Depends(current_user)) -> dict:
    try:
        return learning.reject(sid, user.id, body.note)
    except learning.LearningError as e:
        raise _bad(e) from e


@router.get("/glossary")
def glossary() -> dict:
    return {"items": learning.glossary_list()}


class GlossaryIn(BaseModel):
    name: str = Field(max_length=255)
    meaning: str = Field(max_length=400)
    usual_fix: str = Field("", max_length=400)
    category: str = ""
    active: bool = True


@router.post("/glossary")
def glossary_add(body: GlossaryIn, user: User = Depends(current_user)) -> dict:
    try:
        return learning.glossary_save(None, body.model_dump(), user.id)
    except learning.LearningError as e:
        raise _bad(e) from e


@router.put("/glossary/{gid}")
def glossary_edit(gid: int, body: GlossaryIn, user: User = Depends(current_user)) -> dict:
    try:
        return learning.glossary_save(gid, body.model_dump(), user.id)
    except learning.LearningError as e:
        raise _bad(e) from e


@router.delete("/glossary/{gid}")
def glossary_delete(gid: int, user: User = Depends(current_user)) -> dict:
    try:
        learning.glossary_delete(gid, user.id)
    except learning.LearningError as e:
        raise _bad(e) from e
    return {"deleted": gid}


@router.post("/glossary/test")
def glossary_test(body: dict) -> dict:
    """Which entries a given exception type / message would give the AI."""
    return {"entries": learning.glossary_for(str(body.get("exception_type", ""))[:255], str(body.get("text", ""))[:4000])}
