"""Code findings ([WARN] lines) for L2."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from genie_ai import code_findings as cf
from genie_ai import data_warnings
from genie_ai.api.deps import User, current_user, sees_user_ids
from genie_ai.contracts import IntegrationError

router = APIRouter(tags=["code-findings"])


class FindingIn(BaseModel):
    status: str | None = None
    l2_cause: str | None = Field(None, max_length=4000)
    l2_fix: str | None = Field(None, max_length=4000)
    fixed_in: str | None = Field(None, max_length=50)
    jira_key: str | None = Field(None, max_length=50)


@router.get("/code-findings")
def listing(status: str = "open", bot: str = "", kind: str = "code", user: User = Depends(current_user)) -> dict:
    """kind: code ([WARNING] – for developers) | data ([WARNING] [DATA] – input problems) | all"""
    return cf.listing("" if status == "all" else status, bot, sees_user_ids(user), "" if kind == "all" else kind)


class KeywordsIn(BaseModel):
    keywords: list[str] = Field(default_factory=list, max_length=50)


@router.get("/data-warnings/keywords")
def get_keywords() -> dict:
    return {"keywords": data_warnings.keywords(), "defaults": data_warnings.DEFAULT_KEYWORDS}


@router.post("/data-warnings/keywords")
def set_keywords(body: KeywordsIn, user: User = Depends(current_user)) -> dict:
    try:
        return {"keywords": data_warnings.set_keywords(body.keywords, user.id)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/code-findings/{fid}")
def get(fid: int, user: User = Depends(current_user)) -> dict:
    try:
        return cf.get(fid, sees_user_ids(user))
    except KeyError:
        raise HTTPException(404, "Code finding not found") from None


@router.post("/code-findings/{fid}")
def update(fid: int, body: FindingIn, user: User = Depends(current_user)) -> dict:
    try:
        return cf.update(fid, user.id, **body.model_dump())
    except KeyError:
        raise HTTPException(404, "Code finding not found") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/code-findings/{fid}/ai-suggestion")
def ai_suggestion(fid: int, force: bool = False, user: User = Depends(current_user)) -> dict:
    """AI advice on how to handle this finding – only on request; L2 decides what to keep."""
    from genie_ai.l2_suggest import SuggestError, suggest_finding

    try:
        return suggest_finding(fid, user.id, force)
    except KeyError:
        raise HTTPException(404, "Code finding not found") from None
    except SuggestError as e:
        raise HTTPException(409, str(e)) from e


@router.post("/code-findings/{fid}/jira")
def raise_jira(fid: int, user: User = Depends(current_user)) -> dict:
    try:
        return cf.raise_jira(fid, user.id)
    except KeyError:
        raise HTTPException(404, "Code finding not found") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except IntegrationError as e:
        raise HTTPException(502, str(e)) from e
