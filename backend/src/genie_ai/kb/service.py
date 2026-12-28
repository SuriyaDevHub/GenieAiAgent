"""Knowledge-base use cases: import Jira (CSV or straight from epics), preprocess, review fixes, embed, index, search."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC
from pathlib import Path

import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from genie_ai.config import Settings, get_settings
from genie_ai.contracts import IntegrationError
from genie_ai.db import (
    ControlSetting,
    EmbeddingCache,
    IndexVersion,
    Job,
    KbDocument,
    KbImport,
    audit,
    session_scope,
    utcnow,
)
from genie_ai.kb import jira_source, snapshot
from genie_ai.kb.embedder import get_embedder
from genie_ai.kb.extract import (
    KEEP_KEY,
    NO_FIX_REASON,
    NOISE,
    PreparedDoc,
    estimate_tokens,
    prepare_document,
    render_text,
)
from genie_ai.kb.jira_import import read_csv, row_to_fields, suggest_mapping, validate_mapping
from genie_ai.kb.vector_index import active_index, build_index, save_index
from genie_ai.masking.masker import LeakGate, get_masker


class KbError(Exception):
    pass


# ── Jobs ─────────────────────────────────────────────────────────────────────────────
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kb-job")


def submit_job(kind: str, user: str, fn: Callable[[int], dict]) -> int:
    with session_scope() as s:
        job = Job(kind=kind, created_by=user)
        s.add(job)
        s.flush()
        job_id = job.id

    def run() -> None:
        _update_job(job_id, status="running", message="started")
        try:
            result = fn(job_id)
            _update_job(job_id, status="succeeded", progress=1.0, message="done", result=result, finished=True)
        except Exception as exc:  # noqa: BLE001 – reported to the UI
            _update_job(job_id, status="failed", message=str(exc)[:2000], finished=True)

    _executor.submit(run)
    return job_id


def _update_job(job_id: int, finished: bool = False, **fields) -> None:
    with session_scope() as s:
        job = s.get(Job, job_id)
        if job is None:
            return
        for k, v in fields.items():
            setattr(job, k, v)
        if finished:
            job.finished_at = utcnow()


# ── Imports ──────────────────────────────────────────────────────────────────────────
def _prepare_kwargs(settings: Settings) -> dict:
    return dict(
        masker=get_masker(),
        leak_gate=LeakGate(get_masker()),
        library_namespaces=settings.library_namespaces,
        include_statuses=settings.kb_include_statuses,
        require_resolution_text=settings.kb_require_resolution_text,
        max_chars=settings.kb_doc_max_chars,
        min_fix_score=settings.kb_fix_min_score,
        keep=keep_keys(),
    )


# ── value filter: tickets "not useful for the KB" and the ones L2 brought back ───────
def keep_keys() -> set[str]:
    with session_scope() as s:
        row = s.get(ControlSetting, KEEP_KEY)
        return set((row.value or {}).get("keys") or []) if row else set()


def set_keep(doc_id: int, keep: bool, user: str) -> dict:
    """Bring a filtered ticket back into the KB (keep=True), or let the filter decide again (keep=False)."""
    settings = get_settings()
    with session_scope() as s:
        d = s.get(KbDocument, doc_id)
        if d is None:
            raise KbError("Document not found")
        row = s.get(ControlSetting, KEEP_KEY) or ControlSetting(key=KEEP_KEY, value={"keys": []})
        keys = set((row.value or {}).get("keys") or [])
        keys = keys | {d.jira_key} if keep else keys - {d.jira_key}
        row.value, row.updated_by = {"keys": sorted(keys)}, user
        s.merge(row)
        reasons = [r for r in (d.exclude_reason or "").split("; ") if r and not r.startswith(NOISE)]
        why = (d.extraction or {}).get("noise")
        if not keep and why:
            reasons.append(f"{NOISE}: {why}")
        d.exclude_reason = "; ".join(reasons)
        d.included = not reasons
        apply_fix(d, settings)
        audit(s, user, "kb.document.keep" if keep else "kb.document.unkeep", "kb_document", doc_id,
              jira_key=d.jira_key)
        return {"id": d.id, "jira_key": d.jira_key, "included": d.included, "exclude_reason": d.exclude_reason}


def filtered(offset: int = 0, limit: int = 50) -> dict:
    """Tickets the value filter took out, newest version of each, with the reason."""
    with session_scope() as s:
        latest: dict[str, KbDocument] = {}
        for d in s.scalars(select(KbDocument).join(KbImport, KbImport.id == KbDocument.import_id)
                           .where(KbImport.source.in_(["csv", "jira"]) | KbImport.source.is_(None))
                           .order_by(KbDocument.import_id, KbDocument.id)):
            latest[d.jira_key] = d
        keep = keep_keys()
        rows = [d for d in latest.values() if NOISE in (d.exclude_reason or "") or d.jira_key in keep]
        why = Counter((d.extraction or {}).get("noise") or "" for d in rows if d.jira_key not in keep)
        rows.sort(key=lambda d: (d.jira_key in keep, d.jira_key))
        return {"total": len(rows), "by_reason": {k: v for k, v in why.most_common() if k},
                "items": [{"id": d.id, "jira_key": d.jira_key, "summary": d.summary, "status": d.status,
                           "reason": (d.extraction or {}).get("noise") or "", "kept": d.jira_key in keep}
                          for d in rows[offset:offset + limit]]}


def create_import(filename: str, data: bytes, user: str) -> KbImport:
    settings = get_settings()
    table = read_csv(data)
    with session_scope() as s:
        imp = KbImport(
            filename=filename[:255],
            uploaded_by=user,
            row_count=len(table.rows),
            columns=table.columns,
            mapping=suggest_mapping(table.columns),
            filters={
                "include_statuses": settings.kb_include_statuses,
                "require_resolution_text": settings.kb_require_resolution_text,
            },
        )
        s.add(imp)
        s.flush()
        settings.uploads_dir.mkdir(parents=True, exist_ok=True)
        path = settings.uploads_dir / f"import_{imp.id}.csv"
        path.write_bytes(data)
        imp.raw_path = str(path)
        audit(s, user, "kb.import.uploaded", "kb_import", imp.id, rows=imp.row_count, filename=imp.filename)
        s.flush()
        s.expunge(imp)
        return imp


def update_mapping(import_id: int, mapping: dict[str, list[str]], filters: dict, user: str) -> KbImport:
    with session_scope() as s:
        imp = _get_import(s, import_id)
        errors = validate_mapping(mapping, imp.columns)
        if errors:
            raise KbError("; ".join(errors))
        imp.mapping = mapping
        imp.filters = {
            "include_statuses": list(filters.get("include_statuses") or []),
            "require_resolution_text": bool(filters.get("require_resolution_text", True)),
        }
        audit(s, user, "kb.import.mapping_saved", "kb_import", import_id, fields=sorted(mapping))
        s.flush()
        s.expunge(imp)
        return imp


def _get_import(s: Session, import_id: int) -> KbImport:
    imp = s.get(KbImport, import_id)
    if imp is None:
        raise KbError(f"Import {import_id} not found")
    return imp


def _load_rows(imp: KbImport) -> list[dict]:
    if not imp.raw_path or not Path(imp.raw_path).exists():
        if imp.source == "jira":
            raise KbError("The fetched tickets were removed after processing – use 'Refresh from Jira' to read them again")
        raise KbError("The raw file was removed after processing – upload the export again to re-process it")
    if imp.source == "jira":
        return json.loads(Path(imp.raw_path).read_text(encoding="utf-8"))
    table = read_csv(Path(imp.raw_path).read_bytes())
    errors = validate_mapping(imp.mapping, table.columns)
    if errors:
        raise KbError("; ".join(errors))
    return [row_to_fields(r, table.columns, imp.mapping) for r in table.rows]


def _prepare(rows: list[dict[str, str]], imp: KbImport, settings: Settings) -> list[PreparedDoc]:
    kwargs = _prepare_kwargs(settings)
    kwargs["include_statuses"] = imp.filters.get("include_statuses", settings.kb_include_statuses)
    kwargs["require_resolution_text"] = imp.filters.get("require_resolution_text", True)
    return [prepare_document(r, **kwargs) for r in rows]


def preview_import(import_id: int, limit: int = 10) -> dict:
    settings = get_settings()
    with session_scope() as s:
        imp = _get_import(s, import_id)
        rows = _load_rows(imp)
        docs = _prepare(rows[:limit], imp, settings)
    return {"sample_size": len(docs), "documents": [d.__dict__ for d in docs]}


def _carry_over(s: Session, import_id: int, d: PreparedDoc) -> dict:
    """Keep earlier review decisions and AI extractions for the same ticket (re-import must not lose work)."""
    prev = s.scalars(select(KbDocument).where(KbDocument.jira_key == d.jira_key, KbDocument.import_id != import_id,
                                              KbDocument.symptom_text.is_not(None))
                     .order_by(KbDocument.id.desc())).all()
    reviewed = next((p for p in prev if p.review_status in ("approved", "rejected")), None)
    if reviewed is not None:  # a reviewer's decision on the same ticket wins, even if the parsing improved
        return {"review_status": reviewed.review_status, "reviewed_by": reviewed.reviewed_by,
                "reviewed_at": reviewed.reviewed_at, "root_cause": reviewed.root_cause,
                "resolution": reviewed.resolution, "fix_source": reviewed.fix_source, "tier": reviewed.tier,
                "evidence": reviewed.evidence, "ai": reviewed.ai}
    ai = next((p for p in prev if p.fix_source == "ai" and p.ai), None)
    if ai is not None and d.tier != "A" and ai.symptom_text == d.symptom_text:
        return {"root_cause": ai.root_cause, "resolution": ai.resolution, "fix_source": "ai", "tier": "B",
                "evidence": ai.evidence, "ai": ai.ai, "review_status": "pending"}
    return {}


def apply_fix(doc: KbDocument, settings: Settings, **changes) -> None:
    """Change the cause / fix / tier / review of a document and re-render the indexed text."""
    for k, v in changes.items():
        setattr(doc, k, v)
    if doc.symptom_text is None:
        return
    text = render_text(doc.symptom_text, doc.root_cause or "", doc.resolution or "", settings.kb_doc_max_chars)
    doc.masked_text = text
    doc.text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    doc.est_tokens = estimate_tokens(text)
    reasons = [r for r in (doc.exclude_reason or "").split("; ") if r]
    if doc.review_status == "rejected":
        doc.included = False
        doc.exclude_reason = "rejected by reviewer"
        return
    if (doc.resolution or doc.root_cause) and NO_FIX_REASON in reasons:
        reasons.remove(NO_FIX_REASON)
    if doc.exclude_reason == "rejected by reviewer":
        reasons = []
    doc.exclude_reason = "; ".join(reasons)
    doc.included = not reasons


def _process(import_id: int, user: str, job_id: int, settings: Settings) -> dict:
    with session_scope() as s:
        imp = _get_import(s, import_id)
        imp.status = "processing"
        imp.error = None
    try:
        with session_scope() as s:
            imp = _get_import(s, import_id)
            rows = _load_rows(imp)
            docs: dict[str, PreparedDoc] = {}
            no_key = 0
            for i, r in enumerate(rows):
                d = _prepare([r], imp, settings)[0]
                if not d.jira_key:
                    no_key += 1
                    continue
                docs[d.jira_key] = d  # later rows win (duplicates in the export)
                if i % 50 == 0:
                    _update_job(job_id, progress=0.5 + 0.4 * i / max(1, len(rows)), message=f"{i}/{len(rows)} tickets")
            s.execute(delete(KbDocument).where(KbDocument.import_id == import_id))
            reasons: Counter[str] = Counter()
            masking: Counter[str] = Counter()
            tiers: Counter[str] = Counter()
            for d in docs.values():
                row = KbDocument(import_id=import_id, **d.__dict__)
                carried = _carry_over(s, import_id, d)
                if carried:
                    apply_fix(row, settings, **carried)
                s.add(row)
                masking.update(d.masking_counts)
                tiers[row.tier or "C"] += 1
                for reason in filter(None, (row.exclude_reason or "").split("; ")):
                    reasons[reason.split(":")[0].split("'")[0].strip()] += 1
            s.flush()
            included = s.scalars(select(KbDocument).where(KbDocument.import_id == import_id,
                                                          KbDocument.included.is_(True))).all()
            stats = {
                "rows": len(rows),
                "documents": len(docs),
                "duplicates_in_file": len(rows) - len(docs) - no_key,
                "missing_key": no_key,
                "included": len(included),
                "excluded": len(docs) - len(included),
                "exclude_reasons": dict(reasons),
                "with_exception": sum(1 for d in included if d.exception_type),
                "est_tokens": sum(d.est_tokens for d in included),
                "masked_values": dict(masking),
                "tiers": dict(tiers),
                "comments": sum(len(d.comments) for d in docs.values()),
            }
            imp.status = "processed"
            imp.stats = {**(imp.stats or {}), **stats}
            if not settings.keep_raw_uploads and imp.raw_path:
                Path(imp.raw_path).unlink(missing_ok=True)
                imp.raw_path = None
            audit(s, user, "kb.import.processed", "kb_import", import_id,
                  included=stats["included"], excluded=stats["excluded"], tiers=stats["tiers"])
            return stats
    except Exception as exc:
        with session_scope() as s:
            imp = _get_import(s, import_id)
            imp.status = "failed"
            imp.error = str(exc)[:2000]
        raise


def process_import(import_id: int, user: str) -> int:
    settings = get_settings()

    def work(job_id: int) -> dict:
        stats = _process(import_id, user, job_id, settings)
        _update_job(job_id, progress=0.9, message="grouping into knowledge articles")
        from genie_ai.kb import articles

        try:
            stats["articles"] = articles.regroup(user)
        except Exception as e:  # noqa: BLE001 – the tickets are in; grouping can be re-run from the console
            stats["articles"] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
        return stats

    return submit_job("kb.process_import", user, work)


# ── Import straight from Jira epics ──────────────────────────────────────────────────
def jira_check(body: dict) -> dict:
    settings = get_settings()
    try:
        return jira_source.check(jira_source.JiraQuery.from_settings(settings, body), settings)
    except IntegrationError as e:
        raise KbError(str(e)) from None


def jira_import(body: dict, user: str) -> int:
    """Read the epics' tickets from Jira in batches, store them like an upload, then preprocess them."""
    settings = get_settings()
    q = jira_source.JiraQuery.from_settings(settings, body)
    if not q.epic_names:
        raise KbError("Enter at least one epic name or epic key")

    def work(job_id: int) -> dict:
        try:
            res = jira_source.fetch(q, settings, lambda m: _update_job(job_id, progress=0.1, message=m))
        except IntegrationError as e:
            raise KbError(str(e)) from None
        found = [e.key for e in res.epics if e.key]
        with session_scope() as s:
            imp = KbImport(
                filename=("Jira: " + ", ".join(e.name for e in res.epics))[:255], uploaded_by=user, source="jira",
                row_count=len(res.rows), columns=[], mapping={},
                filters={"include_statuses": settings.kb_include_statuses,
                         "require_resolution_text": settings.kb_require_resolution_text, "jira": q.as_dict()},
                stats={"jira": {"jql": res.jql, "epics": [e.__dict__ for e in res.epics], "scanned": res.scanned,
                                "kept": res.kept, "comments": res.comments, "truncated": res.truncated}},
            )
            s.add(imp)
            s.flush()
            settings.uploads_dir.mkdir(parents=True, exist_ok=True)
            path = settings.uploads_dir / f"import_{imp.id}.json"
            path.write_text(json.dumps(res.rows, ensure_ascii=False), encoding="utf-8")
            imp.raw_path = str(path)
            import_id = imp.id
            audit(s, user, "kb.import.jira", "kb_import", import_id, epics=found, tickets=res.kept,
                  scanned=res.scanned)
        _update_job(job_id, progress=0.5, message=f"{res.kept} tickets read – preprocessing")
        stats = _process(import_id, user, job_id, settings)
        with session_scope() as s:
            imp = _get_import(s, import_id)
            j = dict((imp.stats or {}).get("jira") or {})
            j["last_sync"] = utcnow().isoformat()
            j["own"] = res.own
            imp.stats = {**(imp.stats or {}), "jira": j}
        _update_job(job_id, progress=0.9, message="grouping into knowledge articles")
        from genie_ai.kb import articles

        try:
            stats["articles"] = articles.regroup(user)
        except Exception as e:  # noqa: BLE001 – the import is stored; grouping can be run again from Overview
            stats["articles"] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
        return {"import_id": import_id, **stats}

    return submit_job("kb.jira_import", user, work)


def _upsert(import_id: int, rows: list[dict], user: str, settings: Settings) -> dict:
    """Incremental sync: replace only the tickets that changed; every other ticket of the source stays as it is."""
    with session_scope() as s:
        imp = _get_import(s, import_id)
        docs = {d.jira_key: d for d in (_prepare([r], imp, settings)[0] for r in rows) if d.jira_key}
        if docs:
            s.execute(delete(KbDocument).where(KbDocument.import_id == import_id, KbDocument.jira_key.in_(list(docs))))
        new = changed = 0
        for d in docs.values():
            prev = s.scalar(select(KbDocument).where(KbDocument.jira_key == d.jira_key).order_by(KbDocument.id.desc()))
            if prev is None:
                new += 1
            elif prev.text_hash != d.text_hash:
                changed += 1
            row = KbDocument(import_id=import_id, **d.__dict__)
            carried = _carry_over(s, import_id, d)
            if carried:
                apply_fix(row, settings, **carried)
            s.add(row)
        s.flush()
        total = s.scalar(select(func.count(KbDocument.id)).where(KbDocument.import_id == import_id)) or 0
        imp.status = "processed"
        imp.row_count = int(total)
        audit(s, user, "kb.import.synced", "kb_import", import_id, read=len(rows), new=new, changed=changed)
    return {"read": len(rows), "new": new, "changed": changed}


SYNC_OVERLAP_H = 24  # Jira reads "updated >=" in the user's time zone – a day of overlap never misses a change


def jira_sync(import_id: int, user: str, full: bool = False, then_pipeline: bool = True) -> int:
    """Read what changed in Jira since the last sync (or everything with full=True) into the same source."""
    from datetime import datetime, timedelta

    settings = get_settings()
    with session_scope() as s:
        imp = _get_import(s, import_id)
        if imp.source != "jira":
            raise KbError("Only Jira sources can be synced – upload the CSV again")
        query = dict((imp.filters or {}).get("jira") or {})
        last = ((imp.stats or {}).get("jira") or {}).get("last_sync", "")
    q = jira_source.JiraQuery.from_settings(settings, query)

    def work(job_id: int) -> dict:
        started = datetime.now(UTC)
        since = ""
        if last and not full:
            try:
                since = (datetime.fromisoformat(last) - timedelta(hours=SYNC_OVERLAP_H)).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                since = ""
        try:
            res = jira_source.fetch(q, settings, lambda m: _update_job(job_id, progress=0.2, message=m), since=since)
        except IntegrationError as e:
            raise KbError(str(e)) from None
        _update_job(job_id, progress=0.5, message=f"{res.kept} changed ticket(s) read – preprocessing")
        out = _upsert(import_id, res.rows, user, settings)
        with session_scope() as s:
            imp = _get_import(s, import_id)
            j = dict((imp.stats or {}).get("jira") or {})
            hist = list(j.get("history") or [])[-19:] + [{"at": started.isoformat(), "since": since or "full",
                                                          "read": res.kept, "own": res.own, **out}]
            j.update(last_sync=started.isoformat(), jql=res.jql, history=hist)
            imp.stats = {**(imp.stats or {}), "jira": j, "documents": s.scalar(
                select(func.count(KbDocument.id)).where(KbDocument.import_id == import_id)) or 0}
        if then_pipeline and (out["new"] or out["changed"]):
            _update_job(job_id, progress=0.7, message="grouping into knowledge articles")
            from genie_ai.kb import articles

            out["articles"] = articles.regroup(user)
        return {"import_id": import_id, "since": since or "full", "own": res.own, **out}

    return submit_job("kb.jira_sync", user, work)


def due_syncs() -> list[int]:
    """Jira sources whose schedule says a sync is due (Sources → schedule, stored in the database)."""
    from datetime import datetime, timedelta

    from genie_ai.kb import articles

    every = int(articles.settings().get("sync_every_hours") or 0)
    if every <= 0:
        return []
    now = datetime.now(UTC)
    out = []
    with session_scope() as s:
        for imp in s.scalars(select(KbImport).where(KbImport.source == "jira", KbImport.status == "processed")):
            last = ((imp.stats or {}).get("jira") or {}).get("last_sync", "")
            try:
                ok = not last or datetime.fromisoformat(last) <= now - timedelta(hours=every)
            except ValueError:
                ok = True
            if ok:
                out.append(imp.id)
    return out


def start_due_syncs() -> list[int]:
    """Start the scheduled syncs that are due – none while a sync is still queued or running."""
    with session_scope() as s:
        busy = s.scalar(select(func.count(Job.id)).where(Job.kind == "kb.jira_sync",
                                                         Job.status.in_(["queued", "running"])))
    if busy:
        return []
    return [jira_sync(i, "genie-ai (schedule)") for i in due_syncs()[:1]]


def jira_refresh(import_id: int, user: str) -> int:
    with session_scope() as s:
        imp = _get_import(s, import_id)
        if imp.source != "jira":
            raise KbError("Only Jira imports can be refreshed – upload the CSV again")
        query = dict((imp.filters or {}).get("jira") or {})
    return jira_import(query, user)


# ── Review of fixes (managers and L2) ───────────────────────────────────────────────
def clean_user_text(message: str | None, steps: list[str] | None) -> dict | None:
    """L2's "What to tell the user": masked, short, must pass the plain-language check."""
    from genie_ai import plain_language

    if message is None and steps is None:
        return None
    m = get_masker()
    msg = m.mask((message or "").strip()).text[:300]
    st = [m.mask(x.strip()).text[:200] for x in (steps or []) if x and x.strip()][:3]
    if not (msg or st):
        return {}
    r = plain_language.check(msg, st)
    if not r["ok"]:
        raise KbError("“What to tell the user” is too technical: " + "; ".join(h["hint"] for h in r["hints"][:3]))
    if LeakGate(m).scan(" ".join([msg, *st])):
        raise KbError("“What to tell the user” still contains personal data – remove it and try again")
    return {"message": msg, "steps": st}


def review_document(doc_id: int, action: str, user: str, root_cause: str | None = None,
                    resolution: str | None = None, user_message: str | None = None,
                    user_steps: list[str] | None = None) -> KbDocument:
    settings = get_settings()
    masker = get_masker()
    gate = LeakGate(masker)
    with session_scope() as s:
        doc = s.get(KbDocument, doc_id)
        if doc is None:
            raise KbError("Document not found")
        changes: dict = {"reviewed_by": user, "reviewed_at": utcnow()}
        if action == "approve":
            rc = doc.root_cause if root_cause is None else masker.mask(root_cause.strip()).text
            fx = doc.resolution if resolution is None else masker.mask(resolution.strip()).text
            if not (rc or fx):
                raise KbError("Write the root cause or the fix before approving")
            if gate.scan(f"{rc}\n{fx}"):
                raise KbError("The text still contains personal data after masking – remove it and try again")
            edited = (rc != doc.root_cause) or (fx != doc.resolution)
            ut = clean_user_text(user_message, user_steps)
            if ut is not None:
                doc.user_text = ut or None
            changes.update(review_status="approved", tier="A", root_cause=rc, resolution=fx,
                           fix_source="reviewer" if edited else doc.fix_source)
        elif action == "reject":
            changes.update(review_status="rejected")
        elif action == "reset":
            changes.update(review_status="pending" if (doc.resolution or doc.root_cause) else None,
                           tier="B" if (doc.resolution or doc.root_cause) else "C", reviewed_by=None, reviewed_at=None)
            if doc.exclude_reason == "rejected by reviewer":
                changes["exclude_reason"] = "" if (doc.resolution or doc.root_cause) else NO_FIX_REASON
        else:
            raise KbError(f"unknown action '{action}'")
        apply_fix(doc, settings, **changes)
        audit(s, user, f"kb.document.{action}", "kb_document", doc_id, jira_key=doc.jira_key, tier=doc.tier)
        s.flush()
        s.expunge(doc)
        return doc


def delete_import(import_id: int, user: str) -> None:
    with session_scope() as s:
        imp = _get_import(s, import_id)
        if imp.raw_path:
            Path(imp.raw_path).unlink(missing_ok=True)
        s.execute(delete(KbDocument).where(KbDocument.import_id == import_id))
        s.delete(imp)
        audit(s, user, "kb.import.deleted", "kb_import", import_id)


# ── Index ────────────────────────────────────────────────────────────────────────────
def _docs_for_index(s: Session, import_ids: list[int] | None) -> list[KbDocument]:
    q = (
        select(KbDocument)
        .join(KbImport, KbImport.id == KbDocument.import_id)
        .where(KbDocument.included.is_(True), KbImport.status == "processed")
    )
    if import_ids:
        q = q.where(KbDocument.import_id.in_(import_ids))
    latest: dict[str, KbDocument] = {}
    for d in s.scalars(q.order_by(KbDocument.import_id)):
        latest[d.jira_key] = d  # same ticket in several imports → newest import wins
    from genie_ai.kb.articles import member_keys

    sources = dict(s.execute(select(KbImport.id, KbImport.source)).all())
    in_article = member_keys(s)  # their article card stands for them
    seen_hash: set[str] = set()
    out: list[KbDocument] = []
    for d in latest.values():
        src = sources.get(d.import_id)
        if src == "group":
            continue  # old group cards: replaced by knowledge articles
        if src in ("csv", "jira", None) and d.jira_key in in_article:
            continue
        if d.text_hash in seen_hash:
            continue
        seen_hash.add(d.text_hash)
        out.append(d)
    return out


def estimate_index(import_ids: list[int] | None) -> dict:
    settings = get_settings()
    embedder = get_embedder(settings)
    with session_scope() as s:
        docs = _docs_for_index(s, import_ids)
        hashes = {d.text_hash for d in docs}
        cached_hashes: set[str] = set()
        if hashes:
            cached_hashes = hashes & set(
                s.scalars(select(EmbeddingCache.text_hash).where(EmbeddingCache.model == embedder.model))
            )
        cached = len(cached_hashes)
        tokens_new = sum(d.est_tokens for d in docs if d.text_hash not in cached_hashes)
    return {
        "documents": len(docs),
        "already_embedded": cached,
        "to_embed": len(docs) - cached,
        "est_tokens": tokens_new,
        "est_cost_usd": round(tokens_new / 1_000_000 * settings.embedding_price_per_1m_tokens, 4),
        "provider": embedder.name,
        "model": embedder.model,
        "dimensions": embedder.dimensions,
    }


def build_index_job(import_ids: list[int] | None, user: str) -> int:
    settings = get_settings()

    def work(job_id: int) -> dict:
        embedder = get_embedder(settings)
        with session_scope() as s:
            docs = _docs_for_index(s, import_ids)
            if not docs:
                raise KbError("No included documents to index – process a Jira import first")
            items = [(d.id, d.text_hash, d.masked_text, d.est_tokens) for d in docs]
            cache = {
                c.text_hash: np.frombuffer(c.vector, dtype=np.float32)
                for c in s.scalars(
                    select(EmbeddingCache).where(
                        EmbeddingCache.model == embedder.model,
                        EmbeddingCache.text_hash.in_([h for _, h, _, _ in items]),
                    )
                )
                if c.dimensions == embedder.dimensions
            }
        todo = [(h, t, tok) for _, h, t, tok in items if h not in cache]
        tokens_used = 0
        batch = settings.embedding_batch_size
        for start in range(0, len(todo), batch):
            chunk = todo[start : start + batch]
            vecs = embedder.embed([t for _, t, _ in chunk])
            reported = getattr(embedder, "last_usage_tokens", 0)  # real count from the platform when available
            tokens_used += reported or sum(tok for _, _, tok in chunk)
            with session_scope() as s:
                for (h, _, _), v in zip(chunk, vecs, strict=True):
                    cache[h] = v
                    s.merge(EmbeddingCache(model=embedder.model, text_hash=h, dimensions=embedder.dimensions,
                                           vector=v.astype(np.float32).tobytes()))
            _update_job(job_id, progress=0.9 * (start + len(chunk)) / max(1, len(todo)),
                        message=f"embedded {start + len(chunk)}/{len(todo)} new documents")

        ids = [i for i, _, _, _ in items]
        matrix = np.vstack([cache[h] for _, h, _, _ in items]).astype(np.float32)
        index = build_index(ids, matrix)
        with session_scope() as s:
            version = (s.scalar(select(func.max(IndexVersion.version))) or 0) + 1
            directory = settings.index_dir / f"v{version}"
            cost = round(tokens_used / 1_000_000 * settings.embedding_price_per_1m_tokens, 4)
            manifest = {
                "version": version, "provider": embedder.name, "model": embedder.model,
                "dimensions": embedder.dimensions, "doc_count": len(ids), "created_by": user,
                "created_at": utcnow().isoformat(), "env": settings.env,
            }
            checksum = save_index(index, directory, manifest)
            for v in s.scalars(select(IndexVersion).where(IndexVersion.is_active.is_(True))):
                v.is_active = False
            s.add(IndexVersion(
                version=version, created_by=user, provider=embedder.name, model=embedder.model,
                dimensions=embedder.dimensions, doc_count=len(ids), path=str(directory.resolve()), checksum=checksum,
                is_active=True, tokens_used=tokens_used, cost_usd=cost, import_ids=import_ids or [],
            ))
            audit(s, user, "kb.index.built", "index_version", version, docs=len(ids), tokens=tokens_used)
        active_index.load(version, directory, checksum, embedder.model)
        _set_status("loaded", f"v{version} · {active_index.size} docs", version)
        snap = upload_snapshot(version, user)
        return {"version": version, "documents": len(ids), "new_embeddings": len(todo),
                "tokens_used": tokens_used, "cost_usd": cost, "snapshot": snap}

    return submit_job("kb.build_index", user, work)


def upload_snapshot(version: int, user: str) -> dict:
    """Copy an index version to the object store. A failure never fails the build – retry from the console."""
    settings = get_settings()
    if not settings.index_snapshot_enabled:
        return {"status": "off"}
    with session_scope() as s:
        v = s.get(IndexVersion, version)
        if v is None:
            raise KbError(f"Index version {version} not found")
        directory = Path(v.path)
    try:
        out = snapshot.upload(version, directory)
    except Exception as e:  # noqa: BLE001
        with session_scope() as s:
            audit(s, user, "kb.index.snapshot_failed", "index_version", version, error=type(e).__name__)
        return {"status": "failed", "error": f"{type(e).__name__}: {str(e)[:200]}"}
    with session_scope() as s:
        audit(s, user, "kb.index.snapshot", "index_version", version, key=out["key"], bytes=out["bytes"])
    return {"status": "uploaded", **out}


def _local_dir(v: IndexVersion) -> Path:
    """Where the files of a version are: the stored path, or data_dir/index/v<n> when the stored path is relative to
    another start folder / an older copy of the service (so the folder uvicorn is started from does not matter)."""
    stored = Path(v.path)
    if stored.is_absolute() and (stored / "index.faiss").is_file():
        return stored
    return (get_settings().index_dir / f"v{v.version}").resolve()


def _ensure_local(v: IndexVersion) -> Path:
    """The local files for a version; restored from the snapshot when missing or damaged (no re-embedding)."""
    directory = _local_dir(v)
    if snapshot.local_ok(directory, v.checksum) or not get_settings().index_snapshot_enabled:
        v.path = str(directory)
        return directory
    snapshot.restore(v.version, directory, v.checksum)
    v.path = str(directory)  # saved by the caller's session
    return directory


def activate_version(version: int, user: str) -> None:
    with session_scope() as s:
        target = s.get(IndexVersion, version)
        if target is None:
            raise KbError(f"Index version {version} not found")
        try:
            directory = _ensure_local(target)
        except snapshot.SnapshotError as e:
            raise KbError(f"Index v{version} files are missing and could not be restored: {e}") from e
        active_index.load(version, directory, target.checksum, target.model)
        _set_status("loaded", f"v{version} · {active_index.size} docs", version)
        for v in s.scalars(select(IndexVersion).where(IndexVersion.is_active.is_(True))):
            v.is_active = False
        target.is_active = True
        audit(s, user, "kb.index.activated", "index_version", version)


# Why the knowledge base is (not) in use – shown in the header, on the Embeddings page and on incidents.
index_status: dict = {"state": "not_built", "reason": "no index has been built yet", "version": None, "at": None}
_RETRY_S = 60
_last_try = 0.0
_load_lock = threading.Lock()


def _set_status(state: str, reason: str, version: int | None) -> None:
    index_status.update(state=state, reason=reason, version=version, at=utcnow().isoformat())


def load_active_index(force: bool = True) -> dict:
    """Load the active index version. Never raises: on failure the reason is kept and ensure_index_loaded() retries
    (every poll cycle, after each login – the S3 bucket may be a passkey that only arrives then – and on search)."""
    global _last_try
    with _load_lock:
        _last_try = time.monotonic()
        with session_scope() as s:
            v = s.scalar(select(IndexVersion).where(IndexVersion.is_active.is_(True)))
            if v is None:
                active_index.clear()
                _set_status("not_built", "no index has been built yet", None)
                return dict(index_status)
            try:
                model = get_embedder(get_settings()).model  # the name the embedder records on each index
            except Exception:  # noqa: BLE001 – cannot tell; load anyway
                model = ""
            if v.model and model and v.model != model:
                active_index.clear()
                _set_status("model_mismatch", f"index v{v.version} was built with {v.model} but the service now uses "
                            f"{model} – rebuild the index", v.version)
                return dict(index_status)
            try:
                active_index.load(v.version, _ensure_local(v), v.checksum, v.model)
                _set_status("loaded", f"v{v.version} · {active_index.size} docs", v.version)
            except Exception as e:  # noqa: BLE001 – service keeps running; retried later
                active_index.clear()
                reason = str(e) if isinstance(e, (snapshot.SnapshotError, RuntimeError)) else type(e).__name__
                _set_status("failed", f"index v{v.version} not loaded: {reason[:300]}", v.version)
                log.warning("active index v%s not loaded: %s", v.version, reason)
        return dict(index_status)


def ensure_index_loaded() -> bool:
    """Cheap check used before searches and by the poller: retries a failed load at most once a minute."""
    if active_index.loaded:
        return True
    if time.monotonic() - _last_try < _RETRY_S and index_status["at"] is not None:
        return False
    return load_active_index()["state"] == "loaded"


log = logging.getLogger(__name__)

TEST_SENTENCE = "Connection test: TestStack.White.AutomationException Couldn't find window for <ISIN_1>"


def check_embedding_connection() -> dict:
    """Embed one fixed, already-masked sentence to prove the auth chain and model work. Costs ~20 tokens."""
    import time as _t

    from genie_ai.connectors.ai_auth import get_ai_auth
    from genie_ai.contracts import AiAuthError

    settings = get_settings()
    started = _t.perf_counter()
    try:
        embedder = get_embedder(settings)
        vec = embedder.embed([TEST_SENTENCE])[0]
        ok, error = True, None
        dims = int(vec.shape[0])
    except (AiAuthError, RuntimeError, ValueError) as e:
        ok, error, dims = False, str(e), None
    except Exception as e:  # noqa: BLE001 – show the type only; messages may contain URLs
        ok, error, dims = False, f"{type(e).__name__}: {str(e)[:200]}", None
    return {
        "ok": ok,
        "error": error,
        "provider": settings.embedding_provider,
        "model": settings.embedding_model,
        "dimensions": dims,
        "expected_dimensions": settings.embedding_dimensions,
        "usage_tokens": getattr(locals().get("embedder"), "last_usage_tokens", 0) if ok else 0,
        "latency_ms": round((_t.perf_counter() - started) * 1000),
        "auth": get_ai_auth(settings).describe(),
    }


def search(text: str, top_k: int | None = None) -> dict:
    settings = get_settings()
    if not active_index.loaded:
        raise KbError("No active index – build one in Knowledge base → Index")
    embedder = get_embedder(settings)
    if embedder.model != active_index.model:
        raise KbError(f"Active index was built with '{active_index.model}' but the service uses "
                      f"'{embedder.model}' – rebuild the index")
    masked = get_masker().mask(text)
    query = masked.text[: settings.kb_doc_max_chars * 2]
    vec = embedder.embed([query])[0]
    hits = active_index.search(vec, top_k or settings.retrieval_top_k)
    with session_scope() as s:
        docs = {d.id: d for d in s.scalars(select(KbDocument).where(KbDocument.id.in_([h.doc_id for h in hits])))}
        results = []
        for h in hits:
            d = docs.get(h.doc_id)
            if d is None:
                continue
            band = ("high" if h.score >= settings.high_confidence_threshold
                    else "similar" if h.score >= settings.similarity_threshold else "low")
            results.append({
                "doc_id": d.id, "jira_key": d.jira_key, "score": round(h.score, 4), "band": band,
                "summary": d.summary, "exception_type": d.exception_type, "text": d.masked_text,
                "tier": d.tier or "B", "fix_source": d.fix_source or "", "review_status": d.review_status or "",
                "verified_fix": (d.tier or "B") == "A",
                "group_members": next((e.get("members") for e in d.evidence or [] if e.get("members")), []),
            })
    return {"masked_query": query, "masking_counts": masked.counts, "index_version": active_index.version,
            "thresholds": {"similar": settings.similarity_threshold, "high": settings.high_confidence_threshold},
            "results": results}
