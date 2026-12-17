"""Knowledge base: Jira import → preprocessing → embeddings → FAISS index → search test."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import func, or_, select

from genie_ai.api.deps import User, current_user
from genie_ai.api.schemas import DocumentPatch, IndexRequest, JiraQueryIn, MappingIn, ReviewIn, SearchIn
from genie_ai.config import get_settings
from genie_ai.db import IndexVersion, KbDocument, KbImport, audit, session_scope
from genie_ai.kb import fix_extract, service, snapshot
from genie_ai.kb.jira_import import FIELD_HINTS, MULTI_FIELDS, REQUIRED_FIELDS
from genie_ai.kb.vector_index import active_index

router = APIRouter(prefix="/kb", tags=["knowledge-base"])
MAX_CSV_BYTES = 50 * 1024 * 1024


def _imp(i: KbImport) -> dict:
    return {"id": i.id, "filename": i.filename, "uploaded_at": i.uploaded_at, "uploaded_by": i.uploaded_by,
            "row_count": i.row_count, "columns": i.columns, "mapping": i.mapping, "filters": i.filters,
            "status": i.status, "stats": i.stats, "raw_available": bool(i.raw_path), "error": i.error,
            "source": i.source or "csv", "jira": (i.filters or {}).get("jira")}


def _wrap(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except service.KbError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/fields")
def fields() -> dict:
    return {"fields": list(FIELD_HINTS), "required": sorted(REQUIRED_FIELDS), "multi": sorted(MULTI_FIELDS)}


@router.post("/imports")
async def upload(file: UploadFile = File(...), user: User = Depends(current_user)) -> dict:
    data = await file.read(MAX_CSV_BYTES + 1)
    if len(data) > MAX_CSV_BYTES:
        raise HTTPException(413, "CSV larger than 50 MB")
    try:
        return _imp(service.create_import(file.filename or "jira.csv", data, user.id))
    except ValueError as e:
        raise HTTPException(400, f"Could not read CSV: {e}") from e


@router.get("/imports")
def list_imports() -> list[dict]:
    with session_scope() as s:
        return [_imp(i) for i in s.scalars(select(KbImport).order_by(KbImport.id.desc()))]


@router.get("/imports/{import_id}")
def get_import(import_id: int) -> dict:
    with session_scope() as s:
        i = s.get(KbImport, import_id)
        if i is None:
            raise HTTPException(404, "Import not found")
        return _imp(i)


@router.put("/imports/{import_id}/mapping")
def save_mapping(import_id: int, body: MappingIn, user: User = Depends(current_user)) -> dict:
    return _imp(_wrap(service.update_mapping, import_id, body.mapping, body.filters, user.id))


@router.get("/imports/{import_id}/preview")
def preview(import_id: int, limit: int = Query(10, ge=1, le=50)) -> dict:
    return _wrap(service.preview_import, import_id, limit)


@router.post("/imports/{import_id}/process")
def process(import_id: int, user: User = Depends(current_user)) -> dict:
    return {"job_id": _wrap(service.process_import, import_id, user.id)}


# ── Straight from Jira epics ─────────────────────────────────────────────────────────
@router.get("/jira/config")
def jira_config() -> dict:
    st = get_settings()
    return {"project_key": st.kb_jira_project_key, "ticket_project_key": st.jira_project_key,
            "epic_names": st.kb_jira_epic_names, "summary_text": st.kb_jira_summary_text,
            "extra_jql": st.kb_jira_extra_jql, "max_comments": st.kb_jira_max_comments,
            "page_size": st.kb_jira_page_size, "max_issues": st.kb_jira_max_issues,
            "epic_link_jql": st.kb_jira_epic_link_jql, "jira_configured": bool(st.jira_base_url),
            "root_cause_field": st.kb_jira_root_cause_field, "resolution_field": st.kb_jira_resolution_field}


@router.post("/jira/check")
def jira_check(body: JiraQueryIn) -> dict:
    return _wrap(service.jira_check, body.model_dump())


@router.post("/jira/import")
def jira_import(body: JiraQueryIn, user: User = Depends(current_user)) -> dict:
    return {"job_id": _wrap(service.jira_import, body.model_dump(), user.id)}


@router.post("/imports/{import_id}/refresh")
def jira_refresh(import_id: int, user: User = Depends(current_user)) -> dict:
    return {"job_id": _wrap(service.jira_refresh, import_id, user.id)}


@router.delete("/imports/{import_id}")
def delete(import_id: int, user: User = Depends(current_user)) -> dict:
    _wrap(service.delete_import, import_id, user.id)
    return {"deleted": import_id}


@router.get("/documents")
def documents(import_id: int | None = None, included: bool | None = None, q: str = "",
              offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)) -> dict:
    with session_scope() as s:
        stmt = select(KbDocument)
        if import_id is not None:
            stmt = stmt.where(KbDocument.import_id == import_id)
        if included is not None:
            stmt = stmt.where(KbDocument.included.is_(included))
        if q:
            like = f"%{q}%"
            stmt = stmt.where(or_(KbDocument.jira_key.ilike(like), KbDocument.summary.ilike(like),
                                  KbDocument.exception_type.ilike(like)))
        total = s.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = s.scalars(stmt.order_by(KbDocument.id).offset(offset).limit(limit))
        return {"total": total, "items": [{
            "id": d.id, "import_id": d.import_id, "jira_key": d.jira_key, "status": d.status,
            "summary": d.summary, "exception_type": d.exception_type, "signature": d.signature,
            "est_tokens": d.est_tokens, "included": d.included, "exclude_reason": d.exclude_reason,
            "masking_counts": d.masking_counts, "text": d.masked_text} for d in rows]}


@router.patch("/documents/{doc_id}")
def patch_document(doc_id: int, body: DocumentPatch, user: User = Depends(current_user)) -> dict:
    with session_scope() as s:
        d = s.get(KbDocument, doc_id)
        if d is None:
            raise HTTPException(404, "Document not found")
        d.included = body.included
        d.exclude_reason = "" if body.included else (body.exclude_reason or "excluded by reviewer")
        audit(s, user.id, "kb.document.updated", "kb_document", doc_id, included=body.included)
        return {"id": d.id, "included": d.included, "exclude_reason": d.exclude_reason}


# ── Review of fixes (managers + L2) ──────────────────────────────────────────────────
def _doc(d: KbDocument, group_size: int = 1) -> dict:
    return {"id": d.id, "import_id": d.import_id, "jira_key": d.jira_key, "status": d.status, "created": d.created,
            "resolved": d.resolved, "summary": d.summary, "exception_type": d.exception_type,
            "tier": d.tier or "", "fix_source": d.fix_source or "", "root_cause": d.root_cause or "",
            "resolution": d.resolution or "", "symptom": d.symptom_text or d.masked_text,
            "evidence": d.evidence or [], "comments": d.comments or [], "sections": d.sections, "review_status": d.review_status or "",
            "reviewed_by": d.reviewed_by, "reviewed_at": d.reviewed_at, "ai": d.ai, "included": d.included,
            "exclude_reason": d.exclude_reason, "group_key": d.group_key or "", "group_size": group_size,
            "user_text": d.user_text or None}


@router.get("/review")
def review_list(tier: str = "", review: str = "", q: str = "", import_id: int | None = None, source: str = "",
                offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)) -> dict:
    """The newest version of each ticket, most frequent problem first (known-issue groups)."""
    with session_scope() as s:
        stmt = select(KbDocument).join(KbImport, KbImport.id == KbDocument.import_id).where(
            KbImport.status == "processed", or_(KbImport.source.is_(None), KbImport.source != "group"))
        if import_id is not None:
            stmt = stmt.where(KbDocument.import_id == import_id)
        latest: dict[str, KbDocument] = {}
        for d in s.scalars(stmt.order_by(KbDocument.import_id)):
            latest[d.jira_key] = d
        docs = list(latest.values())
        groups: dict[str, int] = {}
        for d in docs:
            if d.group_key:
                groups[d.group_key] = groups.get(d.group_key, 0) + 1
        counts = {"A": 0, "B": 0, "C": 0, "pending": 0, "approved": 0, "rejected": 0, "total": len(docs),
                  "ai_extracted": sum(1 for d in docs if d.fix_source == "ai")}
        sources: dict[str, int] = {}
        for d in docs:
            sources[d.fix_source or "none"] = sources.get(d.fix_source or "none", 0) + 1
        for d in docs:
            counts[d.tier or "C"] = counts.get(d.tier or "C", 0) + 1
            if d.review_status in ("pending", "approved", "rejected"):
                counts[d.review_status] += 1
        if tier:
            docs = [d for d in docs if (d.tier or "C") == tier]
        if review:
            docs = [d for d in docs if (d.review_status or "none") == review]
        if source:
            docs = [d for d in docs if (d.fix_source or "none") == source]
        if q:
            ql = q.lower()
            docs = [d for d in docs if ql in f"{d.jira_key} {d.summary} {d.exception_type} {d.resolution}".lower()]
        order = {"B": 0, "C": 1, "A": 2}
        docs.sort(key=lambda d: (-groups.get(d.group_key or "", 1), order.get(d.tier or "C", 3),
                                 d.group_key or "", d.jira_key))
        return {"total": len(docs), "counts": counts, "sources": sources,
                "items": [_doc(d, groups.get(d.group_key or "", 1)) for d in docs[offset:offset + limit]]}


@router.post("/documents/{doc_id}/review")
def review_doc(doc_id: int, body: ReviewIn, user: User = Depends(current_user)) -> dict:
    d = _wrap(service.review_document, doc_id, body.action, user.id, body.root_cause, body.resolution,
              body.user_message, body.user_steps)
    return _doc(d)


@router.post("/ai-extract/estimate")
def ai_extract_estimate(body: IndexRequest) -> dict:
    return fix_extract.estimate(body.import_ids)


@router.post("/ai-extract")
def ai_extract(body: IndexRequest, user: User = Depends(current_user)) -> dict:
    def work(job_id: int) -> dict:
        return fix_extract.run(body.import_ids, user.id,
                               lambda i, n: service._update_job(job_id, progress=i / max(1, n),
                                                                message=f"{i}/{n} tickets"))
    return {"job_id": service.submit_job("kb.ai_extract", user.id, work)}


@router.post("/embedding/test")
def embedding_test(user: User = Depends(current_user)) -> dict:
    result = service.check_embedding_connection()
    with session_scope() as s:
        audit(s, user.id, "ai.embedding.test", "ai_platform", "", ok=result["ok"], model=result["model"])
    return result


@router.post("/index/estimate")
def estimate(body: IndexRequest) -> dict:
    return _wrap(service.estimate_index, body.import_ids)


@router.post("/index/build")
def build(body: IndexRequest, user: User = Depends(current_user)) -> dict:
    return {"job_id": _wrap(service.build_index_job, body.import_ids, user.id)}


@router.get("/index/versions")
def versions() -> dict:
    with session_scope() as s:
        items = [{"version": v.version, "created_at": v.created_at, "created_by": v.created_by,
                  "provider": v.provider, "model": v.model, "dimensions": v.dimensions, "doc_count": v.doc_count,
                  "is_active": v.is_active, "tokens_used": v.tokens_used, "cost_usd": v.cost_usd}
                 for v in s.scalars(select(IndexVersion).order_by(IndexVersion.version.desc()).limit(50))]
    enabled = get_settings().index_snapshot_enabled
    for it in items:
        it["snapshot"] = snapshot.exists(it["version"]) if enabled else None
    return {"loaded_version": active_index.version, "snapshot_enabled": enabled, "items": items,
            "status": dict(service.index_status)}


@router.post("/index/reload")
def reload_index(user: User = Depends(current_user)) -> dict:
    """Load the active index again (after fixing a passkey, restoring files, …)."""
    return service.load_active_index()


@router.post("/index/versions/{version}/snapshot")
def upload_snapshot(version: int, user: User = Depends(current_user)) -> dict:
    out = _wrap(service.upload_snapshot, version, user.id)
    if out.get("status") == "failed":
        raise HTTPException(502, f"Snapshot upload failed: {out['error']}")
    return out


@router.post("/index/versions/{version}/activate")
def activate(version: int, user: User = Depends(current_user)) -> dict:
    _wrap(service.activate_version, version, user.id)
    return {"active": version}


@router.post("/search")
def search(body: SearchIn, _: User = Depends(current_user)) -> dict:
    out = _wrap(service.search, body.text, body.top_k)
    if body.bot or body.task:
        from genie_ai.triage.engine import rank_by_task

        out["results"] = rank_by_task(out["results"], body.bot, body.task, get_settings().task_match_boost)
    return out


# ── Problem groups: similar tickets decided once, one card per group in the index ───────────
from pydantic import BaseModel as _Model  # noqa: E402

from genie_ai.kb import groups  # noqa: E402


def _g(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except groups.GroupError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/groups")
def group_list(status: str = "") -> dict:
    return groups.listing(status)


class RegroupIn(_Model):
    similarity: str = "normal"


@router.post("/groups/rebuild")
def group_rebuild(body: RegroupIn, user: User = Depends(current_user)) -> dict:
    if body.similarity not in groups.THRESHOLDS:
        raise HTTPException(400, "similarity must be strict, normal or loose")
    return {"job_id": service.submit_job("kb.groups", user.id, lambda _job: groups.regroup(user.id, body.similarity))}


class Solution(_Model):
    kind: str = "fix"
    text: str = ""
    source: str = "reviewer"


class GroupApproveIn(_Model):
    title: str = ""
    root_cause: str = ""
    solutions: list[Solution] = []
    user_message: str | None = None
    user_steps: list[str] | None = None


@router.post("/groups/{gid}/approve")
def group_approve(gid: int, body: GroupApproveIn, user: User = Depends(current_user)) -> dict:
    return _g(groups.approve, gid, user.id, title=body.title, root_cause=body.root_cause,
              solutions=[x.model_dump() for x in body.solutions], user_message=body.user_message,
              user_steps=body.user_steps)


@router.post("/groups/{gid}/reject")
def group_reject(gid: int, user: User = Depends(current_user)) -> dict:
    _g(groups.reject, gid, user.id)
    return {"rejected": gid}


class MergeIn(_Model):
    into: int


@router.post("/groups/{gid}/merge")
def group_merge(gid: int, body: MergeIn, user: User = Depends(current_user)) -> dict:
    _g(groups.merge, gid, body.into, user.id)
    return {"merged": gid, "into": body.into}


@router.post("/groups/split/{doc_id}")
def group_split(doc_id: int, user: User = Depends(current_user)) -> dict:
    _g(groups.split, doc_id, user.id)
    return {"split": doc_id}
