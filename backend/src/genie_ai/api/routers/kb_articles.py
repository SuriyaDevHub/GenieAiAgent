"""Knowledge articles: overview, review, browse, ask, and keeping Jira in sync."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from genie_ai.api.deps import User, current_user
from genie_ai.kb import ai_fix, articles, ask, service
from genie_ai.l2_suggest import SuggestError

router = APIRouter(prefix="/kb", tags=["knowledge-articles"])


def _a(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except (articles.ArticleError, ask.AskError, service.KbError) as e:
        raise HTTPException(400, str(e)) from e
    except SuggestError as e:
        raise HTTPException(409, str(e)) from e
    except KeyError as e:
        raise HTTPException(404, "Article not found") from e


@router.get("/overview")
def overview() -> dict:
    return articles.overview()


@router.get("/articles")
def article_list(status: str = "", q: str = "", bot: str = "", view: str = "",
                 offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)) -> dict:
    return articles.listing(status, q, bot, view, offset, limit)


@router.get("/articles/{aid}")
def article_detail(aid: int) -> dict:
    return _a(articles.detail, aid)


class SolutionIn(BaseModel):
    kind: str = "fix"
    text: str = ""
    source: str = "L2"


class ArticleIn(BaseModel):
    title: str | None = None
    problem: str | None = None
    root_cause: str | None = None
    rca_status: str | None = None
    symptoms: list[str] | None = None
    error_signatures: list[str] | None = None
    investigation: list[str] | None = None
    validation: list[str] | None = None
    prevention: list[str] | None = None
    solutions: list[SolutionIn] | None = None
    user_message: str | None = None
    user_steps: list[str] | None = None


def _values(body: ArticleIn) -> dict:
    v = body.model_dump(exclude_unset=True)
    if body.solutions is not None:
        v["solutions"] = [x.model_dump() for x in body.solutions]
    return v


@router.put("/articles/{aid}")
def article_save(aid: int, body: ArticleIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.save, aid, user.id, _values(body))


@router.post("/articles/{aid}/publish")
def article_publish(aid: int, body: ArticleIn, user: User = Depends(current_user)) -> dict:
    """L2 approves = published: the article answers users (when its cause is not merely suspected)."""
    return _a(articles.save, aid, user.id, _values(body), publish=True)


# ── AI fix suggestion (on click, cost shown first; L2-only until a user's rerun proves it) ─────────
@router.post("/articles/{aid}/ai-fix/estimate")
def ai_fix_estimate(aid: int) -> dict:
    return _a(ai_fix.estimate, aid)


class AiFixIn(BaseModel):
    force: bool = False


@router.post("/articles/{aid}/ai-fix")
def ai_fix_suggest(aid: int, body: AiFixIn, user: User = Depends(current_user)) -> dict:
    return _a(ai_fix.suggest, aid, user.id, body.force)


class ProvenIn(BaseModel):
    index: int
    incident_id: int


@router.post("/articles/{aid}/ai-fix-proven")
def ai_fix_proven(aid: int, body: ProvenIn, user: User = Depends(current_user)) -> dict:
    return _a(ai_fix.mark_proven, aid, body.index, body.incident_id, user.id)


class BulkIn(BaseModel):
    limit: int = 50


@router.post("/ai-fix-bulk/estimate")
def ai_fix_bulk_estimate(body: BulkIn) -> dict:
    return ai_fix.bulk_estimate(max(1, min(body.limit, 200)))


@router.post("/ai-fix-bulk")
def ai_fix_bulk(body: BulkIn, user: User = Depends(current_user)) -> dict:
    """Manager: one background job; stops at today's AI share for L2 advice."""
    try:
        ai_fix._ai_on()
    except SuggestError as e:
        raise HTTPException(409, str(e)) from e
    limit = max(1, min(body.limit, 200))

    def work(job_id: int) -> dict:
        return ai_fix.bulk(user.id, limit, lambda i, n: service._update_job(job_id, progress=i / max(1, n),
                                                                             message=f"{i}/{n} articles"))
    return {"job_id": service.submit_job("kb.ai_fix", user.id, work)}


class StatusIn(BaseModel):
    status: str  # confirm | review | retired | rejected
    reason: str = ""


@router.post("/articles/{aid}/status")
def article_status(aid: int, body: StatusIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.set_status, aid, user.id, body.status, body.reason)


@router.post("/articles/{aid}/grouping-ok")
def article_grouping_ok(aid: int, user: User = Depends(current_user)) -> dict:
    return _a(articles.grouping_ok, aid, user.id)


class RestoreIn(BaseModel):
    version: int


@router.post("/articles/{aid}/restore")
def article_restore(aid: int, body: RestoreIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.restore, aid, body.version, user.id)


class MergeIn(BaseModel):
    into: int


@router.post("/articles/{aid}/merge")
def article_merge(aid: int, body: MergeIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.merge, aid, body.into, user.id)


class SplitIn(BaseModel):
    keys: list[str]


@router.post("/articles/{aid}/split")
def article_split(aid: int, body: SplitIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.split, aid, body.keys, user.id)


class MoveIn(BaseModel):
    jira_key: str
    target: int | None = None  # None = an article of its own


@router.post("/articles/move")
def article_move(body: MoveIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.move, body.jira_key, body.target, user.id)


# ── optional "same problem?" answers ──────────────────────────────────────────────────
@router.get("/pairs")
def pairs(limit: int = Query(5, ge=1, le=20)) -> dict:
    return articles.next_pairs(limit)


class PairIn(BaseModel):
    a: str
    b: str
    label: str


@router.post("/pairs/label")
def pair_label(body: PairIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.label_pair, body.a, body.b, body.label, user.id)


@router.get("/pairs/metrics")
def pair_metrics() -> dict:
    return articles.metrics()


# ── ask ───────────────────────────────────────────────────────────────────────────────
class AskIn(BaseModel):
    text: str
    bot: str = ""
    task: str = ""
    top_k: int = 8


@router.post("/ask")
def ask_search(body: AskIn) -> dict:
    return _a(ask.search, body.text, bot=body.bot, task=body.task, top_k=max(1, min(body.top_k, 20)))


class ExplainIn(BaseModel):
    text: str
    ids: list[int]


@router.post("/ask/explain/estimate")
def ask_explain_estimate(body: ExplainIn) -> dict:
    return _a(ask.explain_estimate, body.text, body.ids)


@router.post("/ask/explain")
def ask_explain(body: ExplainIn, user: User = Depends(current_user)) -> dict:
    return _a(ask.explain, body.text, body.ids, user.id)


# ── managers: grouping, settings, sync ────────────────────────────────────────────────
@router.post("/articles-regroup")
def regroup(user: User = Depends(current_user)) -> dict:
    return {"job_id": service.submit_job("kb.regroup", user.id, lambda _job: articles.regroup(user.id))}


@router.get("/articles-settings")
def get_settings_() -> dict:
    return articles.settings()


class SettingsIn(BaseModel):
    group: float | None = None
    strong: float | None = None
    related: float | None = None
    rca_conflict: float | None = None
    weights: dict[str, float] | None = None
    auto_publish: bool | None = None
    sync_every_hours: int | None = None


@router.put("/articles-settings")
def put_settings(body: SettingsIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.save_settings, body.model_dump(), user.id)


class SyncIn(BaseModel):
    full: bool = False


@router.post("/imports/{import_id}/sync")
def sync(import_id: int, body: SyncIn, user: User = Depends(current_user)) -> dict:
    """Read what changed in Jira since the last sync (full=True: everything again), then regroup."""
    return {"job_id": _a(service.jira_sync, import_id, user.id, body.full)}


# ── Review board: problem families, lanes, approve a family, AI drafts ───────────────
from genie_ai.kb import families  # noqa: E402


@router.get("/board")
def review_board(bot: str = "", family: int | None = None, lane: str = "") -> dict:
    return families.board(bot, family, lane)


class RebuildIn(BaseModel):
    size: str | None = None  # tight | normal | broad


@router.post("/families/rebuild")
def families_rebuild(body: RebuildIn | None = None, user: User = Depends(current_user)) -> dict:
    if body and body.size:
        return _a(families.set_family_size, body.size, user.id)
    return families.rebuild(user.id)


class FamilyIn(BaseModel):
    name: str


@router.put("/families/{fid}")
def family_rename(fid: int, body: FamilyIn, user: User = Depends(current_user)) -> dict:
    return _a(families.rename, fid, body.name, user.id)


@router.post("/families/{fid}/approve")
def family_approve(fid: int, user: User = Depends(current_user)) -> dict:
    return _a(families.approve_family, fid, user.id)


@router.post("/approve-batches/{batch}/undo")
def family_approve_undo(batch: str, user: User = Depends(current_user)) -> dict:
    return _a(families.undo_approve, batch[:40], user.id)


class BotIn(BaseModel):
    bot: str = ""


@router.post("/families/name/estimate")
def families_name_estimate(body: BotIn) -> dict:
    return families.name_estimate(body.bot)


@router.post("/families/name")
def families_name(body: BotIn, user: User = Depends(current_user)) -> dict:
    return _a(families.name_with_ai, body.bot, user.id)


class DraftIn(BaseModel):
    family: int | None = None
    bot: str = ""
    lane: str = "fix"
    max_cost: float | None = None  # stop when the spend reaches this (L2 accepted it after the estimate)


def _draft_ids(body: DraftIn) -> list[int]:
    if body.lane not in families.LANES:
        raise HTTPException(400, "Unknown lane")
    return families.draft_ids(body.family, body.bot, body.lane)[:200]


@router.post("/families/draft/estimate")
def families_draft_estimate(body: DraftIn) -> dict:
    ids = _draft_ids(body)
    return {**ai_fix.bulk_estimate(len(ids) or 1, ids), "lane": body.lane, "family": body.family}


@router.post("/families/draft")
def families_draft(body: DraftIn, user: User = Depends(current_user)) -> dict:
    """AI drafts of a workaround and fix for each article in the lane – one background job, stops at the cost limit."""
    try:
        ai_fix._ai_on()
    except SuggestError as e:
        raise HTTPException(409, str(e)) from e
    ids = _draft_ids(body)
    if not ids:
        raise HTTPException(400, "Nothing to draft here")
    cap = body.max_cost if body.max_cost is not None and body.max_cost >= 0 else None

    def work(job_id: int) -> dict:
        return ai_fix.bulk(user.id, len(ids), lambda i, n: service._update_job(job_id, progress=i / max(1, n),
                                                                                 message=f"{i}/{n} articles"),
                           ids=ids, max_cost=cap)
    return {"job_id": service.submit_job("kb.ai_fix", user.id, work), "articles": len(ids)}
