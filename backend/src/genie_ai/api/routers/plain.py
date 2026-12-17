"""Business-friendly wording: the free plain-language check, its word lists, the review page of the built-in
texts, and the on-click AI rewrite ("Make it business-friendly")."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from genie_ai import l2_suggest, plain_language
from genie_ai.api.deps import User, current_user
from genie_ai.db import audit, session_scope

router = APIRouter(tags=["plain-language"])


class CheckIn(BaseModel):
    message: str = Field("", max_length=3000)
    steps: list[str] = Field(default_factory=list, max_length=10)


class ConfigIn(BaseModel):
    allowed: list[str] | None = Field(None, max_length=100)
    terms: dict[str, str] | None = None


class RewriteIn(BaseModel):
    text: str = Field(..., max_length=3000)
    category: str = Field("", max_length=40)
    ref: str = Field("", max_length=60)


@router.post("/plain-language/check")
def check(body: CheckIn) -> dict:
    return plain_language.check(body.message, body.steps)


@router.get("/plain-language/config")
def get_config() -> dict:
    return plain_language.get_config()


@router.post("/plain-language/config")
def set_config(body: ConfigIn, user: User = Depends(current_user)) -> dict:
    return plain_language.set_config(allowed=body.allowed, terms=body.terms, actor=user.id)


@router.get("/plain-language/review")
def review() -> dict:
    """Every built-in text a user can receive, with its check result – for L2 to sign off once."""
    from genie_ai.rules_store import load_rows
    from genie_ai.triage.engine import DEFAULT_STEPS, DEFAULT_TEXT

    rules, systems = load_rows()
    items = []
    for rid, d in rules:
        items.append({"kind": "rule", "id": rid, "title": d.get("title", ""), "message": d.get("message", ""),
                      "steps": list(d.get("user_steps") or []), "edit": "/intake/rules"})
    for sid, d in systems:
        if d.get("user_message") or d.get("user_steps"):
            items.append({"kind": "system", "id": sid, "title": d.get("name", sid), "message": d.get("user_message", ""),
                          "steps": list(d.get("user_steps") or []), "edit": "/incidents/outages"})
    for cat, (title, msg) in DEFAULT_TEXT.items():
        items.append({"kind": "default", "id": cat, "title": title, "message": msg,
                      "steps": list(DEFAULT_STEPS.get(cat, [])), "edit": ""})
    for it in items:
        it["check"] = plain_language.check(it["message"], it["steps"])
        it["who"] = plain_language.owner_text(it["id"] if it["kind"] == "default" else "")
    return {"items": items, "failing": sum(1 for it in items if not it["check"]["ok"]),
            "owner_text": plain_language.OWNER_TEXT}


@router.get("/plain-language/rewrite/estimate")
def rewrite_estimate(chars: int = 0) -> dict:
    return l2_suggest.rewrite_estimate("x" * max(0, min(chars, 3000)))


@router.post("/plain-language/rewrite")
def rewrite(body: RewriteIn, user: User = Depends(current_user)) -> dict:
    """On click only: the AI rewrites L2 / Jira wording for a Business Ops user. L2 edits the result before saving."""
    try:
        out = l2_suggest.rewrite_for_user(body.text, category=body.category, ref=body.ref)
    except l2_suggest.SuggestError as e:
        raise HTTPException(409, str(e)) from e
    with session_scope() as s:
        audit(s, user.id, "plain_language.ai_rewrite", "text", body.ref or "-", tokens=out.get("tokens"),
              cost_usd=out.get("cost_usd"))
    return out
