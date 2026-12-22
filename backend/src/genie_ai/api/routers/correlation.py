"""Incidents → Correlation (read for everyone signed in; L2 records related / not related – console only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from genie_ai import correlation
from genie_ai.api.deps import User, current_user

router = APIRouter(tags=["correlation"])


@router.get("/correlation")
def get_correlation(days: int = 30, bot: str = "", category: str = "", simulated: bool = False) -> dict:
    return correlation.build(days=days, bot=bot, category=category, include_simulated=simulated)


@router.get("/known-issues/{ki_id}/related")
def related(ki_id: int) -> list[dict]:
    return correlation.related_for(ki_id)


class LinkIn(BaseModel):
    a: int
    b: int
    state: str = Field(pattern="^(related|unrelated|clear)$")
    note: str = Field("", max_length=300)


@router.post("/correlation/links")
def decide(body: LinkIn, user: User = Depends(current_user)) -> dict:
    try:
        return correlation.decide(body.a, body.b, body.state, user.id, body.note)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
