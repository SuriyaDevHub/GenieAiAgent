"""Code findings ([WARN] lines) for L2."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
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


@router.get("/code-findings/{fid}/jira-preview")
def jira_preview(fid: int) -> dict:
    """Exactly what 'Raise Jira ticket' would send (summary + description). Nothing is sent."""
    try:
        return cf.jira_preview(fid)
    except KeyError:
        raise HTTPException(404, "Code finding not found") from None


# ── code fix suggestion from pasted C# code (Phase 1; off until InfoSec agrees) ─────────────
class CodeIn(BaseModel):
    code: str = Field(..., max_length=200_000)
    file_name: str = Field("", max_length=120)
    line: int | None = Field(None, ge=1, le=1_000_000)


class CodeSwitchIn(BaseModel):
    enabled: bool
    note: str = Field("", max_length=300)


@router.get("/code-fix/settings")
def code_fix_settings() -> dict:
    from genie_ai import code_fix

    return code_fix.settings()


@router.post("/code-fix/settings")
def set_code_fix(body: CodeSwitchIn, user: User = Depends(current_user)) -> dict:
    from genie_ai import code_fix

    try:
        return code_fix.set_enabled(body.enabled, body.note, user.id)
    except code_fix.CodeFixError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/code-findings/{fid}/code-fix/check")
def check_code(fid: int, body: CodeIn) -> dict:
    """Free: what would be sent – blocked secrets (line numbers only), lines, cost. No AI call, nothing stored."""
    from genie_ai import code_fix

    try:
        return code_fix.public(code_fix.inspect(body.code, file_name=body.file_name, line=body.line))
    except code_fix.CodeFixError as e:
        raise HTTPException(400, str(e)) from e


class AcceptIn(BaseModel):
    accept: bool = True


@router.post("/code-findings/{fid}/code-fix/accept")
def code_fix_accept(fid: int, body: AcceptIn, user: User = Depends(current_user)) -> dict:
    """L2 accepts the AI code fix – only then is it explained (in words) in the Jira ticket and the KB."""
    try:
        return cf.accept_code_fix(fid, user.id, body.accept)
    except KeyError:
        raise HTTPException(404, "Code finding not found") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/code-findings/{fid}/code-fix/patch")
def code_fix_patch(fid: int, user: User = Depends(current_user)) -> Response:
    """The AI diff as a .patch file for the bot team. Audited."""
    from urllib.parse import quote

    try:
        name, text = cf.patch_text(fid, user.id)
    except KeyError:
        raise HTTPException(404, "Code finding not found") from None
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    return Response(text, media_type="text/x-diff; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{name}"; filename*=UTF-8\'\'{quote(name)}',
        "Cache-Control": "no-store"})


@router.post("/code-findings/{fid}/code-fix")
def code_fix_suggest(fid: int, body: CodeIn, user: User = Depends(current_user)) -> dict:
    """AI change suggestion (diff) for pasted code – advice only; the code itself is never stored."""
    from genie_ai import code_fix

    try:
        return code_fix.suggest(fid, body.code, user.id, file_name=body.file_name, line=body.line)
    except KeyError:
        raise HTTPException(404, "Code finding not found") from None
    except code_fix.CodeFixError as e:
        raise HTTPException(409, str(e)) from e
