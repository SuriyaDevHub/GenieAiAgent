"""Knowledge articles: overview, review, browse, ask, and keeping Jira in sync."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from genie_ai.api.deps import User, current_user
from genie_ai.kb import ai_fix, articles, ask, merging, service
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
    ai_cause_used: int | None = None  # the cause field was filled from this AI cause ("Use as draft")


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


class CauseIn(BaseModel):
    index: int


@router.post("/articles/{aid}/ai-cause/use")
def ai_cause_use(aid: int, body: CauseIn, user: User = Depends(current_user)) -> dict:
    return _a(ai_fix.use_cause, aid, body.index, user.id)


@router.post("/articles/{aid}/ai-cause/dismiss")
def ai_cause_dismiss(aid: int, user: User = Depends(current_user)) -> dict:
    return _a(ai_fix.dismiss_causes, aid, user.id)


class ProvenIn(BaseModel):
    index: int
    incident_id: int


@router.post("/articles/{aid}/ai-fix-proven")
def ai_fix_proven(aid: int, body: ProvenIn, user: User = Depends(current_user)) -> dict:
    return _a(ai_fix.mark_proven, aid, body.index, body.incident_id, user.id)


class BulkIn(BaseModel):
    limit: int = 50
    what: str = "any"  # articles without a fix, without a cause, or either


@router.post("/ai-fix-bulk/estimate")
def ai_fix_bulk_estimate(body: BulkIn) -> dict:
    if body.what not in ("fix", "cause", "any"):
        raise HTTPException(400, "what must be fix, cause or any")
    return ai_fix.bulk_estimate(max(1, min(body.limit, 200)), what=body.what)


@router.post("/ai-fix-bulk")
def ai_fix_bulk(body: BulkIn, user: User = Depends(current_user)) -> dict:
    """Manager: one background job; stops at today's AI share for L2 advice."""
    try:
        ai_fix._ai_on()
    except SuggestError as e:
        raise HTTPException(409, str(e)) from e
    limit = max(1, min(body.limit, 200))
    if body.what not in ("fix", "cause", "any"):
        raise HTTPException(400, "what must be fix, cause or any")

    def work(job_id: int) -> dict:
        return ai_fix.bulk(user.id, limit, lambda i, n: service._update_job(job_id, progress=i / max(1, n),
                                                                             message=f"{i}/{n} articles"), what=body.what)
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


# ── Review queue: three buckets, publish several / undo, AI drafts (cost first) ──────
@router.get("/compare")
def compare() -> dict:
    """Manager: dry run of the grouping on the current tickets, next to what is stored. Writes nothing."""
    return _a(articles.compare)


@router.get("/queue")
def review_queue(bot: str = "", bucket: str = "", q: str = "") -> dict:
    if bucket and bucket not in articles.BUCKETS:
        raise HTTPException(400, "Unknown bucket")
    return articles.queue(bot, bucket, q[:100])


class ManyIn(BaseModel):
    ids: list[int]


@router.post("/articles/publish-many")
def publish_many(body: ManyIn, user: User = Depends(current_user)) -> dict:
    return _a(articles.publish_many, body.ids, user.id)


@router.post("/publish-batches/{batch}/undo")
def publish_undo(batch: str, user: User = Depends(current_user)) -> dict:
    return _a(articles.undo_batch, batch[:40], user.id)


class DraftIn(BaseModel):
    bot: str = ""
    bucket: str = "fix"
    max_cost: float | None = None  # stop when the spend reaches this (L2 accepted it after the estimate)


def _draft_ids(body: DraftIn) -> list[int]:
    if body.bucket not in articles.BUCKETS:
        raise HTTPException(400, "Unknown bucket")
    return articles.draft_ids(body.bot, body.bucket)[:1000]


@router.post("/drafts/estimate")
def drafts_estimate(body: DraftIn) -> dict:
    ids = _draft_ids(body)
    est = ai_fix.bulk_estimate(len(ids) or 1, ids)
    return {**est, **_daily(est), "bucket": body.bucket, "bot": body.bot}


def _daily(est: dict) -> dict:
    """How much of the run fits in today's AI share for L2 advice, and how many days the whole run takes."""
    import math

    from genie_ai.config import get_settings
    from genie_ai.l2_suggest import _used_today, cap_share

    share = int(get_settings().llm_daily_token_cap * cap_share())
    used = _used_today()
    n, tokens = est.get("will_ask") or 0, est.get("tokens") or 0
    per = tokens / n if n else 0
    fits = min(n, int(max(0, share - used) // per)) if per else n
    days = math.ceil(n / max(1, int(share // per))) if per and n else 0
    return {"daily_share_tokens": share, "used_today": used, "fits_today": fits, "days_needed": days,
            "per_article_usd": round(est.get("cost_usd", 0) / n, 6) if n else 0}


@router.post("/drafts")
def drafts(body: DraftIn, user: User = Depends(current_user)) -> dict:
    """AI drafts of a workaround and fix for each article in the bucket – one background job, stops at the cost limit."""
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


# ── Value filter: tickets "not useful for the KB" (L2 can bring one back) ────────────
@router.get("/filtered")
def filtered(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)) -> dict:
    return service.filtered(offset, limit)


class KeepIn(BaseModel):
    keep: bool = True


@router.post("/documents/{doc_id}/keep")
def keep(doc_id: int, body: KeepIn, user: User = Depends(current_user)) -> dict:
    out = _a(service.set_keep, doc_id, body.keep, user.id)
    articles.regroup(user.id)
    return out


# ── merging related articles ─────────────────────────────────────────────────────────
class MergeManyIn(BaseModel):
    target: int
    sources: list[int]
    title_from: int | None = None
    problem_from: int | None = None
    cause_from: int | None = None
    keep_other_causes: bool = True


class ArticlePairIn(BaseModel):
    a: int
    b: int


@router.get("/duplicates")
def kb_duplicates(bot: str = "", limit: int = Query(50, ge=1, le=200)) -> dict:
    return _a(merging.duplicates, bot, limit)


@router.post("/duplicates/not-same")
def kb_not_same(body: ArticlePairIn, user: User = Depends(current_user)) -> dict:
    return _a(merging.not_same, body.a, body.b, user.id)


@router.post("/duplicates/ai-same/estimate")
def kb_ai_same_estimate(body: ArticlePairIn) -> dict:
    return _a(merging.ai_estimate, body.a, body.b)


@router.post("/duplicates/ai-same")
def kb_ai_same(body: ArticlePairIn, user: User = Depends(current_user)) -> dict:
    return _a(merging.ai_same, body.a, body.b, user.id)


@router.post("/merge/preview")
def kb_merge_preview(body: MergeManyIn) -> dict:
    return _a(merging.preview, body.target, body.sources)


@router.post("/merge")
def kb_merge(body: MergeManyIn, user: User = Depends(current_user)) -> dict:
    return _a(merging.merge_many, body.target, body.sources, user.id, title_from=body.title_from,
              problem_from=body.problem_from, cause_from=body.cause_from, keep_other_causes=body.keep_other_causes)


@router.get("/articles/{aid}/merges")
def kb_article_merges(aid: int) -> list[dict]:
    return _a(merging.merges, aid)


@router.post("/merges/{mid}/undo")
def kb_merge_undo(mid: int, user: User = Depends(current_user)) -> dict:
    return _a(merging.undo, mid, user.id)
