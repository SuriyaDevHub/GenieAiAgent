from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select, text

from genie_ai import pilot
from genie_ai.config import get_settings
from genie_ai.db import AuditLog, Job, session_scope
from genie_ai.kb import service as kb_service
from genie_ai.kb.vector_index import active_index

router = APIRouter(tags=["system"])
health_router = APIRouter(tags=["health"])  # no sign-in: used by IIS / monitoring probes


@health_router.get("/health/live")
def live() -> dict:
    return {"status": "ok"}


@health_router.get("/health/ready")
def ready() -> dict:
    checks = {}
    try:
        with session_scope() as s:
            s.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as e:  # noqa: BLE001
        checks["database"] = f"error: {type(e).__name__}"
    checks["index"] = (f"v{active_index.version} ({active_index.size} docs)" if active_index.loaded
                       else kb_service.index_status["reason"])
    return {"status": "ok" if checks["database"] == "ok" else "degraded", "checks": checks}


@router.get("/meta")
def meta() -> dict:
    s = get_settings()
    return {"env": s.env, "version": s.app_version, "embedding_provider": s.embedding_provider,
            "embedding_model": s.embedding_model, "embedding_price_per_1m_tokens": s.embedding_price_per_1m_tokens,
            "thresholds": {"similar": s.similarity_threshold, "high": s.high_confidence_threshold},
            "write_step_markers": s.write_step_markers, "index_version": active_index.version,
            "index_status": {k: kb_service.index_status[k] for k in ("state", "reason", "version")},
            "index_docs": active_index.size,
            "pilot_mode": pilot.get("pilot_mode"),
            "jira_browse_url": (s.jira_browse_url or s.jira_base_url or "").rstrip("/")}


@router.get("/jobs/{job_id}")
def job(job_id: int) -> dict:
    with session_scope() as s:
        j = s.get(Job, job_id)
        if j is None:
            raise HTTPException(404, "Job not found")
        return {"id": j.id, "kind": j.kind, "status": j.status, "progress": j.progress, "message": j.message,
                "result": j.result, "created_by": j.created_by, "created_at": j.created_at,
                "finished_at": j.finished_at}


@router.get("/audit")
def audit_log(limit: int = Query(100, ge=1, le=500)) -> list[dict]:
    with session_scope() as s:
        return [{"id": a.id, "at": a.at, "actor": a.actor, "action": a.action, "entity": a.entity,
                 "entity_id": a.entity_id, "details": a.details}
                for a in s.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit))]
