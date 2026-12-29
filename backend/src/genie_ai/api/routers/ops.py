"""Operations API: incidents, replay, intake, dependency outages, token usage, rules."""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, or_, select

from genie_ai.api.deps import User, current_user, sees_user_ids
from genie_ai.api.routers.rules import DeclareIn, declare_outage, recover_outage
from genie_ai.config import get_settings
from genie_ai.contracts import IntegrationError
from genie_ai.db import (
    DependencyIncident,
    Incident,
    IntakeObject,
    KnownIssue,
    Run,
    TicketRequest,
    TokenUsage,
    VerifiedAnswer,
    audit,
    session_scope,
    utcnow,
)
from genie_ai.intake import log_scan, wrapper_logs
from genie_ai.intake.poller import poller
from genie_ai.intake.processor import (
    IntakeError,
    answered_by,
    process_run,
)
from genie_ai.integrations.jira import raw_log_key
from genie_ai.triage.knowledge import CATEGORIES, get_knowledge
from genie_ai.triage.llm import tokens_used_today

router = APIRouter(tags=["operations"])
MAX_REPLAY_FILES = 50
MAX_REPLAY_BYTES = 5 * 1024 * 1024


def _summary(i: Incident, r: Run | None, show_user: bool = True) -> dict:
    return {
        "id": i.id, "run_id": i.run_id, "created_at": i.created_at, "bot": i.bot,
        "task": i.task or ("Genie wrapper" if r and r.failure_type == "WRAPPER" else ""), "simulated": bool((i.evidence or {}).get("simulated")),
        "origin": r.origin if r else "", "mode": r.mode if r else "", "user_id": (r.user_id if show_user else "hidden") if r and r.user_id else "",
        "log_available": bool(show_user and raw_log_key(r)),
        "failure_type": r.failure_type if r else "", "category": i.category, "source": i.source,
        "rule_id": i.rule_id, "verified": i.verified, "confidence": i.confidence, "state": i.state,
        "title": i.decision.get("title", ""), "exception_type": i.exception_type, "signature": i.signature,
        "rerun": i.decision.get("rerun", {}), "ticket": i.decision.get("ticket", {}),
        "tokens": i.tokens_in + i.tokens_out, "cost_usd": i.cost_usd, "duration_ms": i.duration_ms,
        "known_issue_id": i.known_issue_id, "known_issue": i.decision.get("known_issue"),
        "ki_match": i.ki_match or "", "ki_suggest": i.ki_suggest or None,
        "review_verdict": i.review_verdict or "",
        "answered_by": i.decision.get("answered_by") or answered_by(i.source, i.decision.get("kb_key", "")),
        "trace": i.decision.get("trace", []),
    }


# ── incidents ────────────────────────────────────────────────────────────────────────
@router.get("/incidents")
def list_incidents(category: str | None = None, source: str | None = None, bot: str | None = None,
                   task: str | None = None, origin: str | None = None, known_issue: int | None = None, q: str = "",
                   status: str = "", sort: str = "newest", offset: int = Query(0, ge=0),
                   limit: int = Query(50, ge=1, le=200), user: User = Depends(current_user)) -> dict:
    from genie_ai.intake import lifecycle

    lifecycle.expire_waiting()
    if status and status not in lifecycle.STATUS_BUCKETS:
        raise HTTPException(400, "unknown status")
    with session_scope() as s:
        stmt = select(Incident, Run).join(Run, Run.run_id == Incident.run_id)
        if category:
            stmt = stmt.where(Incident.category == category)
        if source:
            stmt = stmt.where(Incident.source == source)
        if bot:
            stmt = stmt.where(Incident.bot == bot)
        if task:
            stmt = stmt.where(Incident.task == task)
        if origin:
            stmt = stmt.where(Run.origin == origin)
        if known_issue is not None:
            stmt = stmt.where(Incident.known_issue_id == known_issue)
        if q.strip():
            stmt = stmt.where(or_(*_search_conditions(s, q.strip(), sees_user_ids(user))))
        by_state: dict[str, int] = {}
        sub = stmt.subquery()
        for st, n in s.execute(select(sub.c.state, func.count()).group_by(sub.c.state)).all():
            by_state[st] = n
        counts = {k: sum(by_state.get(x, 0) for x in v) for k, v in lifecycle.STATUS_BUCKETS.items()}
        counts["all"] = sum(by_state.values())
        if status:
            stmt = stmt.where(Incident.state.in_(lifecycle.STATUS_BUCKETS[status]))
        total = s.scalar(select(func.count()).select_from(stmt.subquery()))
        order = [Incident.id.asc() if sort == "oldest" else Incident.id.desc()]
        if m := _INC_NO.match(q.strip()):  # the incident with that number first, then text matches (e.g. a user ID)
            order.insert(0, case((Incident.id == int(m.group(1)), 0), else_=1))
        rows = s.execute(stmt.order_by(*order).offset(offset).limit(limit)).all()
        return {"total": total, "counts": counts, "items": [_summary(i, r, sees_user_ids(user)) for i, r in rows]}


_INC_NO = re.compile(r"^(?:#|INC[-\s]?)?(\d{1,9})$", re.I)
_KI_NO = re.compile(r"^KI[-\s]?(\d{1,9})$", re.I)
_JIRA_KEY = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$", re.I)


def _search_conditions(s, q: str, show_user: bool) -> list:
    """What the search box matches: incident number (123, #123, INC-123), known issue (KI-12), Jira key (GIAT-78 –
    the incident's own ticket or its known issue's, also earlier tickets of a regression), run, error, rule, user ID."""
    like = f"%{q}%"
    cond = [Incident.run_id.ilike(like), Incident.exception_type.ilike(like),
            Incident.error_message.ilike(like), Incident.rule_id.ilike(like)]
    if show_user:
        cond.append(Run.user_id.ilike(like))  # find all incidents of one user
    if m := _INC_NO.match(q):
        cond.append(Incident.id == int(m.group(1)))
    elif m := _KI_NO.match(q):
        cond.append(Incident.known_issue_id == int(m.group(1)))
    elif _JIRA_KEY.match(q):
        key = q.upper()
        cond.append(Incident.id.in_(select(TicketRequest.incident_id).where(func.upper(TicketRequest.jira_key) == key)))
        ki_ids = [k.id for k in s.scalars(select(KnownIssue)).all()
                  if (k.jira_key or "").upper() == key or key in [str(x).upper() for x in (k.previous_keys or [])]]
        if ki_ids:
            cond.append(Incident.known_issue_id.in_(ki_ids))
    return cond


@router.get("/incidents/lookup")
def lookup_incident(q: str = Query(..., max_length=200), user: User = Depends(current_user)) -> dict:
    """Top-bar search: an exact incident number opens the incident; anything else goes to the list."""
    m = _INC_NO.match(q.strip())
    if m:
        with session_scope() as s:
            if s.get(Incident, int(m.group(1))) is not None:
                return {"incident_id": int(m.group(1))}
    return {"incident_id": None}


LOG_DOWNLOAD_MAX = 20 * 1024 * 1024  # a larger log is cut to its last 20 MB (the error is at the end)


@router.get("/incidents/{incident_id}/log")
def download_log(incident_id: int, user: User = Depends(current_user)) -> Response:
    """The original (unmasked) bot log for L2 / managers – read from S3, never stored by the service, every
    download audited. The bucket and S3 path are not shown; the file keeps its own name."""
    from genie_ai.connectors.storage import get_log_store, get_store
    from genie_ai.intake.log_keys import relative_key

    settings = get_settings()
    with session_scope() as s:
        i = s.get(Incident, incident_id)
        r = s.get(Run, i.run_id) if i else None
        key = raw_log_key(r)
        if not key:
            raise HTTPException(404, "No original log for this incident (replayed or uploaded runs keep only the file name)")
        origin = r.origin
    store = get_log_store(settings) if origin in ("log_fallback", "wrapper_log") else get_store(settings)
    keys = [key]
    if origin == "log_fallback":
        full = settings.intake_log_prefix + relative_key(key, settings.intake_log_prefix)
        if full != key:
            keys.append(full)
    data, last_err = None, None
    for k in keys:
        try:
            data = store.get(k, LOG_DOWNLOAD_MAX)
            break
        except Exception as e:  # noqa: BLE001 – try the full key next; report without the path
            last_err = e
    if data is None:
        name = type(last_err).__name__ if last_err else "error"
        raise HTTPException(502, f"Could not read the log from storage ({name}). It may have been deleted or moved.")
    filename = key.rsplit("/", 1)[-1] or f"incident-{incident_id}.log"
    with session_scope() as s:
        audit(s, user.id, "incident.log_downloaded", "incident", incident_id, bytes=len(data))
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", filename).replace('"', "")
    return Response(content=data, media_type="text/plain; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename)}',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: int, user: User = Depends(current_user)) -> dict:
    with session_scope() as s:
        i = s.get(Incident, incident_id)
        if i is None:
            raise HTTPException(404, "Incident not found")
        r = s.get(Run, i.run_id)
        out = _summary(i, r, sees_user_ids(user))
        out.update(decision=i.decision, evidence=i.evidence, error_message=i.error_message,
                   status_written=i.status_written,
                   run={"parent_run_id": r.parent_run_id, "bot_version": r.bot_version, "machine": r.machine,
                        "exit_code": r.exit_code, "last_step": r.last_step,
                        "write_step_reached": r.write_step_reached, "started_at": r.started_at,
                        "ended_at": r.ended_at, "utc_offset_min": r.utc_offset_min, "tz_source": r.tz_source}
                       if r else None,
                   verified_answer=_answer_info(s.get(VerifiedAnswer, i.signature) if i.signature else None),
                   closed_at=i.closed_at,
                   outcome=i.outcome or None, review={"by": i.reviewed_by, "at": i.reviewed_at, "verdict": i.review_verdict,
                                              "corrected_category": i.corrected_category, "note": i.review_note},
                   closed_reason=i.closed_reason, ticket_request=_ticket(s.scalar(
                       select(TicketRequest).where(TicketRequest.incident_id == i.id))))
        out["jira"] = _effective_jira(s, i, out["ticket_request"])
        from genie_ai.db import LongRun

        lr = s.scalar(select(LongRun).where(LongRun.run_id == i.run_id))
        out["long_run"] = ({"id": lr.id, "state": lr.state, "minutes_running": lr.minutes_running,
                            "silent_minutes": lr.silent_minutes, "last_step": lr.last_step, "progress": lr.progress,
                            "reports": len(lr.points or []), "first_seen": lr.first_seen.isoformat()}
                           if lr and sees_user_ids(user) else None)
        from genie_ai import run_monitor

        out["runs"] = run_monitor.runs_of_incident(i, sees_user_ids(user)) if sees_user_ids(user) else []
        return out


JIRA_STATE = {"new": "Open", "indeterminate": "In progress", "done": "Done"}


def _effective_jira(s, i: Incident, tr: dict | None) -> dict | None:
    """The Jira ticket that is actually following this incident – its own, or its known issue's – with its real status."""
    from genie_ai.db import JiraTicket, KnownIssue

    key = (tr or {}).get("jira_key") or ""
    ki = s.get(KnownIssue, i.known_issue_id) if i.known_issue_id else None
    if ki is not None and ki.jira_key:
        key = ki.jira_key  # the known issue's ticket (also after a regression got a new one)
    if not key:
        return None
    jt = s.get(JiraTicket, key)
    status = (jt.status if jt and jt.status else JIRA_STATE.get(jt.status_category, "") if jt else "") or "not synced yet"
    if jt is not None and jt.status_category == "done" and jt.resolution:
        status = f"{status} ({jt.resolution})"
    return {"key": key, "status": status, "status_category": jt.status_category if jt else "",
            "assignee": jt.assignee if jt else "", "via_known_issue": bool(ki and ki.jira_key),
            "known_issue_status": ki.status if ki else "", "previous_keys": list(ki.previous_keys or []) if ki else []}


def _ticket(t: TicketRequest | None) -> dict | None:
    if t is None:
        return None
    settings = get_settings()
    jira = None
    if t.jira_key:
        from genie_ai.db import JiraTicket

        with session_scope() as s:
            jt = s.get(JiraTicket, t.jira_key)
            if jt is not None:
                jira = {"status": jt.status, "status_category": jt.status_category, "assignee": jt.assignee,
                        "resolution": jt.resolution, "occurrences": jt.occurrences, "synced_at": jt.synced_at}
    browse = (settings.jira_browse_url or settings.jira_base_url).rstrip("/")
    return {"id": t.id, "source": t.source, "urgency": t.urgency, "comments": t.comments_masked, "status": t.status,
            "jira_key": t.jira_key, "submitted_at": t.submitted_at, "handled_by": t.handled_by, "note": t.note,
            "jira_attempts": t.jira_attempts, "jira_error": t.jira_error, "jira": jira,
            "jira_url": f"{browse}/browse/{t.jira_key}" if browse and t.jira_key else "",
            "jira_enabled": settings.jira_enabled, "jira_create_mode": settings.jira_create_mode}


@router.post("/incidents/replay")
async def replay(files: list[UploadFile] = File(...), bot: str = Form(""), task: str = Form(""),
                 mode: str = Form("attended"),
                 failure_type: str = Form(""), user: User = Depends(current_user)) -> dict:
    """Run historical or sample logs through the full triage. No status file, no outage records."""
    if len(files) > MAX_REPLAY_FILES:
        raise HTTPException(400, f"At most {MAX_REPLAY_FILES} files per replay")
    results = []
    for f in files:
        data = await f.read(MAX_REPLAY_BYTES + 1)
        if len(data) > MAX_REPLAY_BYTES:
            results.append({"file": f.filename, "error": "larger than 5 MB"})
            continue
        from genie_ai.intake.log_outcome import classify
        from genie_ai.intake.log_text import decode_log

        oc = classify(decode_log(data), bot=bot, task=task)
        if not oc.is_error:  # no [ERROR] line: the run did not fail – nothing to diagnose
            results.append({"file": f.filename, "outcome": oc.kind, "warnings": len(oc.warnings),
                            "note": ("No [ERROR] line – no incident" if not oc.expected else
                                     "Only expected errors (" + ", ".join(oc.expected) + ") – treated as warnings, "
                                     "no incident") + (f" ({len(oc.warnings)} warning line(s))" if oc.warnings else "")})
            continue
        run_id = f"replay-{uuid.uuid4().hex[:20]}"
        meta = {"bot": bot, "task": task, "mode": mode, "failure_type": failure_type, "user_id": user.id}
        try:
            inc = process_run(run_id, meta, data, origin="replay", source_key=f.filename or "")
        except IntakeError as e:
            results.append({"file": f.filename, "error": str(e)})
            continue
        results.append({"file": f.filename, "incident_id": inc.id, "category": inc.category, "source": inc.source,
                        "rule_id": inc.rule_id, "title": inc.decision.get("title"),
                        "exception_type": inc.exception_type, "tokens": inc.tokens_in + inc.tokens_out,
                        "cost_usd": inc.cost_usd, "rerun": inc.decision.get("rerun", {}).get("mode")})
    with session_scope() as s:
        audit(s, user.id, "incident.replay", "incident", "", files=len(files))
    return {"results": results}


@router.post("/incidents/{incident_id}/rerun-log")
async def rerun_log(incident_id: int, file: UploadFile = File(...), user: User = Depends(current_user)) -> dict:
    """DEV/UAT test aid until GenieGuard exists: a log file treated as this user's next run of this task.

    No [ERROR] → the rerun worked; the same error → the rerun failed (counts for a known issue in testing too);
    another error → a new incident only. Never counts towards answers or AI suggestions."""
    from genie_ai.intake.followup import apply_outcome
    from genie_ai.intake.log_outcome import classify
    from genie_ai.intake.log_text import decode_log

    if get_settings().env not in ("dev", "uat"):
        raise HTTPException(403, "Uploading a rerun log is a test aid for DEV and UAT only")
    data = await file.read(MAX_REPLAY_BYTES + 1)
    if len(data) > MAX_REPLAY_BYTES:
        raise HTTPException(400, "larger than 5 MB")
    with session_scope() as s:
        inc = s.get(Incident, incident_id)
        if inc is None:
            raise HTTPException(404, "Incident not found")
        run = s.get(Run, inc.run_id)
        meta = {"bot": inc.bot, "task": inc.task, "user_id": run.user_id if run else "", "mode": "attended",
                "started_at": utcnow().isoformat()}
        signature, state = inc.signature, inc.state
    if state in ("RESOLVED",):
        raise HTTPException(400, "This incident is already resolved")
    oc = classify(decode_log(data), bot=meta["bot"], task=meta["task"] or "")
    run_id = f"rerun-{uuid.uuid4().hex[:24]}"
    new_id = None
    result = "success"
    if oc.is_error:
        try:
            new = process_run(run_id, meta, data, origin="rerun_test", source_key=file.filename or "")
        except IntakeError as e:
            raise HTTPException(400, str(e)) from e
        new_id = new.id
        result = "failed" if new.signature and new.signature == signature else ""
    elif oc.warnings:
        from genie_ai import code_findings

        code_findings.record(meta["bot"], meta["task"], meta["user_id"], run_id, oc.warnings)
    if result:
        with session_scope() as s:
            parent = s.get(Incident, incident_id)
            run_ref = parent.run_id
        apply_outcome({"run_id": run_ref, "result": result, "rerun_run_id": run_id, "trigger": "uploaded rerun (test)",
                       "test": True}, actor=user.id)
    from genie_ai import ki_testing

    ki_testing.tick()  # a known issue in testing sees the result at once
    with session_scope() as s:
        audit(s, user.id, "incident.rerun_uploaded", "incident", incident_id, result=result or "other_error",
              outcome=oc.kind, new_incident=new_id)
        parent = s.get(Incident, incident_id)
        ki_status = None
        if parent.known_issue_id:
            from genie_ai.db import KnownIssue

            k = s.get(KnownIssue, parent.known_issue_id)
            ki_status = k.status if k else None
        state = parent.state
    return {"result": result or "other_error", "log": oc.kind, "partial": oc.partial, "warnings": len(oc.warnings),
            "new_incident_id": new_id, "state": state, "known_issue_status": ki_status}


def _answer_info(va: VerifiedAnswer | None) -> dict | None:
    if va is None:
        return None
    return {"approved_by": va.approved_by, "approved_at": va.approved_at, "enabled": va.enabled, "hits": va.hit_count,
            "proven": va.proven_count or 0, "failed": va.failed_count or 0, "answer": va.answer}


class VerifyIn(BaseModel):
    category: str
    title: str = Field(..., max_length=200)
    message: str = Field(..., max_length=800)
    user_steps: list[str] = Field(default_factory=list, max_length=5)
    rerun_safe: bool = False
    technical_summary: str = Field("", max_length=1200)


@router.post("/incidents/{incident_id}/verify")
def verify(incident_id: int, body: VerifyIn, user: User = Depends(current_user)) -> dict:
    """Prod Support approves the answer for this error signature → future runs get it for 0 tokens."""
    if body.category not in CATEGORIES:
        raise HTTPException(400, "Unknown category")
    from genie_ai.masking.masker import LeakGate

    if LeakGate().scan(" ".join([body.title, body.message, *body.user_steps, body.technical_summary])):
        raise HTTPException(400, "The answer contains personal data – remove it before approving")
    with session_scope() as s:
        i = s.get(Incident, incident_id)
        if i is None or not i.signature:
            raise HTTPException(400, "Incident has no error signature to approve")
        va = s.get(VerifiedAnswer, i.signature) or VerifiedAnswer(signature=i.signature, approved_by=user.id)
        if va.answer != body.model_dump():  # a changed answer has to prove itself again
            va.proven_count, va.failed_count = 0, 0
        va.bot, va.answer, va.approved_by, va.approved_at, va.enabled = i.bot, body.model_dump(), user.id, utcnow(), True
        s.add(va)
        audit(s, user.id, "verified_answer.approved", "signature", i.signature, incident=incident_id,
              category=body.category)
    return {"signature": i.signature}


class DecideIn(BaseModel):
    decision: str = Field(..., pattern="^(reuse|once|wrong)$")
    corrected_category: str = ""
    note: str = Field("", max_length=1000)
    answer: VerifyIn | None = None


@router.post("/incidents/{incident_id}/decide")
def decide(incident_id: int, body: DecideIn, user: User = Depends(current_user)) -> dict:
    """One L2 click: review + (optionally) save the answer for everyone + wait for the rerun. Never closes."""
    from genie_ai.intake import lifecycle

    try:
        return lifecycle.decide(incident_id, user.id, body.decision, corrected_category=body.corrected_category,
                                note=body.note, answer=body.answer.model_dump() if body.answer else None)
    except lifecycle.DecisionError as e:
        raise HTTPException(400, str(e)) from e


# ── review queue (Prod Support / Genie L2) ───────────────────────────────────────────
QUEUES = {
    "tickets": "Tickets to raise",
    "fix_failed": "Advice did not fix it",
    "ai": "AI answers to check",
    "unknown": "Not identified",
}


KI_NEEDS_L2 = ("proposed", "regression", "closed_not_fixed", "testing_failed", "ready_to_close", "l1_resolved",
               "reruns_ok")


def _queue_filter(kind: str):
    from genie_ai.db import KnownIssue

    # incidents grouped into a known issue are decided once, on the known issue (not one by one here)
    open_ = and_(Incident.state != "CLOSED", or_(
        Incident.known_issue_id.is_(None),
        Incident.known_issue_id.in_(select(KnownIssue.id).where(KnownIssue.status == "dismissed"))))
    if kind == "tickets":
        return [open_, TicketRequest.status.in_(["pending", "failed"])]
    if kind == "fix_failed":
        return [open_, Incident.state == "FIX_FAILED"]
    if kind == "ai":
        return [open_, Incident.source.in_(["ai", "ai_reuse"]), Incident.review_verdict == ""]
    if kind == "unknown":
        return [open_, Incident.category == "UNKNOWN", Incident.review_verdict == ""]
    raise HTTPException(400, "unknown queue")


@router.get("/review/queue")
def review_queue(kind: str = "tickets", include_replays: bool = False, limit: int = Query(100, ge=1, le=500),
                 user: User = Depends(current_user)) -> dict:
    from genie_ai.intake import lifecycle

    lifecycle.expire_waiting()
    with session_scope() as s:
        def base(k: str):
            q = (select(Incident, Run, TicketRequest).join(Run, Run.run_id == Incident.run_id)
                 .outerjoin(TicketRequest, TicketRequest.incident_id == Incident.id).where(*_queue_filter(k)))
            return q if include_replays else q.where(Run.origin != "replay")

        counts = {k: s.scalar(select(func.count()).select_from(base(k).subquery())) for k in QUEUES}
        rows = s.execute(base(kind).order_by(Incident.id.desc()).limit(limit)).all()
        items = []
        for i, r, t in rows:
            item = _summary(i, r, sees_user_ids(user))
            item.update(ticket_request=_ticket(t), outcome=i.outcome or None, review_verdict=i.review_verdict)
            items.append(item)
        from genie_ai.db import KnownIssue

        kis = [{"id": k.id, "bot": k.bot, "title": k.title, "status": k.status, "jira_key": k.jira_key,
                "l1_checked": (k.l1_check or {}).get("verdict", ""), "reruns_ok": k.status in ("l1_resolved", "reruns_ok"),
                "incidents": s.scalar(select(func.count()).select_from(Incident)
                                      .where(Incident.known_issue_id == k.id, Incident.state != "CLOSED"))}
               for k in s.scalars(select(KnownIssue).where(or_(
                   KnownIssue.status.in_(KI_NEEDS_L2),
                   # the L1 answer users got has not been checked yet (once per known issue)
                   and_(KnownIssue.l1_check.is_(None), KnownIssue.status.not_in(("dismissed", "resolved")))))
                                  .order_by(KnownIssue.last_seen.desc()).limit(50))]
    return {"kind": kind, "queues": [{"kind": k, "label": v, "count": counts[k]} for k, v in QUEUES.items()],
            "items": items, "known_issues": kis}


class ReviewIn(BaseModel):
    verdict: str = Field(..., pattern="^(correct|wrong)$")
    corrected_category: str = ""
    note: str = Field("", max_length=1000)


@router.post("/incidents/{incident_id}/review")
def review(incident_id: int, body: ReviewIn, user: User = Depends(current_user)) -> dict:
    """Prod Support's judgement of the diagnosis – feeds the 'correct category' POC metric."""
    if body.verdict == "wrong" and body.corrected_category not in CATEGORIES:
        raise HTTPException(400, "Choose the correct category")
    with session_scope() as s:
        i = s.get(Incident, incident_id)
        if i is None:
            raise HTTPException(404, "Incident not found")
        i.review_verdict, i.reviewed_by, i.reviewed_at = body.verdict, user.id, utcnow()
        i.corrected_category = body.corrected_category if body.verdict == "wrong" else ""
        i.review_note = body.note
        audit(s, user.id, "incident.reviewed", "incident", incident_id, verdict=body.verdict,
              corrected=i.corrected_category)
    return {"id": incident_id, "verdict": body.verdict}


class CloseIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=200)


@router.post("/incidents/{incident_id}/close")
def close(incident_id: int, body: CloseIn, user: User = Depends(current_user)) -> dict:
    with session_scope() as s:
        i = s.get(Incident, incident_id)
        if i is None:
            raise HTTPException(404, "Incident not found")
        i.state, i.closed_reason, i.closed_at = "CLOSED", body.reason, utcnow()
        audit(s, user.id, "incident.closed", "incident", incident_id, reason=body.reason)
    return {"id": incident_id, "state": "CLOSED"}


class TicketUpdateIn(BaseModel):
    status: str = Field(..., pattern="^(handled|rejected)$")
    note: str = Field("", max_length=1000)
    jira_key: str = Field("", max_length=50, pattern=r"^([A-Z][A-Z0-9]+-\d+)?$")


@router.post("/ticket-requests/{ticket_id}")
def update_ticket(ticket_id: int, body: TicketUpdateIn, user: User = Depends(current_user)) -> dict:
    """POC: L2 raises the Jira ticket by hand and records the key here. Automatic Jira creation comes in W5."""
    with session_scope() as s:
        t = s.get(TicketRequest, ticket_id)
        if t is None:
            raise HTTPException(404, "Ticket request not found")
        t.status, t.note, t.handled_by = body.status, body.note, user.id
        if body.jira_key:
            t.jira_key = body.jira_key
        inc = s.get(Incident, t.incident_id)
        if inc is not None and body.status == "handled" and body.jira_key:
            inc.state = "TICKET_RAISED"
        audit(s, user.id, "ticket.updated", "ticket_request", ticket_id, status=body.status, jira_key=body.jira_key)
    if body.status == "handled" and body.jira_key:  # track the hand-made ticket and tell the user
        from genie_ai.integrations.jira import register_manual
        from genie_ai.notify import events

        register_manual(ticket_id, body.jira_key)
        events.ticket_raised(ticket_id)
    return {"id": ticket_id, "status": body.status}


@router.post("/incidents/{incident_id}/raise-ticket")
def raise_ticket(incident_id: int, user: User = Depends(current_user)) -> dict:
    """L2 raises a Jira ticket for an incident the user did not ask for (e.g. rerun OK, but the bot should handle it)."""
    from genie_ai.intake.followup import create_ticket_request
    from genie_ai.integrations import jira

    with session_scope() as s:
        i = s.get(Incident, incident_id)
        if i is None:
            raise HTTPException(404, "Incident not found")
        run_id, state = i.run_id, i.state
    tid = create_ticket_request(run_id, source="l2", comments="Raised by L2 from the Genie Pulse console", actor=user.id)
    with session_scope() as s:
        tr = s.get(TicketRequest, tid)
        if tr.jira_key:
            return {"ticket_request_id": tid, "jira_key": tr.jira_key}
        if tr.status in ("not_needed", "failed"):
            tr.status = "pending"
        i = s.get(Incident, incident_id)
        if state in ("RESOLVED", "CLOSED"):  # the run is fixed – the ticket is for the record; keep the incident's state
            i.state = state
    if not get_settings().jira_enabled:
        return {"ticket_request_id": tid, "jira_key": ""}
    try:
        out = jira.process_request(tid, actor=user.id)
    except IntegrationError as e:
        raise HTTPException(502, str(e)) from None
    with session_scope() as s:
        i = s.get(Incident, incident_id)
        if state in ("RESOLVED", "CLOSED"):
            i.state = state
    return {"ticket_request_id": tid, **(out or {})}


@router.post("/intake/simulate-submission/{incident_id}")
def simulate_submission(incident_id: int, user: User = Depends(current_user)) -> dict:
    """Dev/UAT helper: behave as if the user clicked 'Raise ticket' in GenieGuard."""
    if get_settings().env == "prod":
        raise HTTPException(403, "Not available in PROD")
    from genie_ai.intake.followup import create_ticket_request

    with session_scope() as s:
        i = s.get(Incident, incident_id)
        if i is None:
            raise HTTPException(404, "Incident not found")
        run_id = i.run_id
    tid = create_ticket_request(run_id, source="user", user_id=user.id, comments="(simulated from the console)",
                                actor=user.id)
    return {"ticket_request_id": tid}


# ── intake ───────────────────────────────────────────────────────────────────────────
@router.get("/intake/status")
def intake_status() -> dict:
    settings = get_settings()
    with session_scope() as s:
        counts = dict(s.execute(select(IntakeObject.status, func.count()).group_by(IntakeObject.status)).all())
        failed = [{"key": o.key, "attempts": o.attempts, "error": o.error, "at": o.updated_at}
                  for o in s.scalars(select(IntakeObject).where(IntakeObject.status == "failed")
                                     .order_by(IntakeObject.updated_at.desc()).limit(20))]
    return {"enabled": settings.intake_enabled, "backend": settings.storage_backend,
            "bucket": settings.s3_bucket, "prefix": settings.s3_prefix,
            "interval_s": settings.intake_poll_interval_s, "log_fallback": settings.intake_log_fallback_enabled,
            **poller.status, "counts": counts, "recent_failures": failed}


@router.post("/intake/poll")
def intake_poll(user: User = Depends(current_user)) -> dict:
    try:
        result = poller.poll_once()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Poll failed: {type(e).__name__}: {str(e)[:300]}") from e
    with session_scope() as s:
        audit(s, user.id, "intake.poll", "intake", "", **result)
    return result


# ── fetch logs (bot log folders) ─────────────────────────────────────────────────────────────
class FetchIn(BaseModel):
    date_from: date | None = None
    date_to: date | None = None
    bot: str | None = Field(None, max_length=100)
    task: str | None = Field(None, max_length=150)
    limit: int = Field(0, ge=0, le=1000)
    recheck_no_error: bool = False  # process logs marked "no error in the log" again
    source: Literal["real", "sim", "wrapper", "wrapper_sim"] = "real"  # sim = the simulator folder (DEV/UAT);
    # wrapper = Wrapper_logs/<bot>/… (the Genie wrapper's own logs), wrapper_sim = the simulator's wrapper logs


@router.get("/intake/fetch/config")
def fetch_config() -> dict:
    s = get_settings()
    d_from, d_to = log_scan.default_range()
    return {"env": s.env, "mode": s.scan_mode, "date_from": d_from.isoformat(), "date_to": d_to.isoformat(),
            "days": s.intake_scan_days, "auto_process": s.auto_process_logs, "limit": s.intake_process_limit,
            "log_bucket_set": bool(s.s3_log_bucket or s.s3_bucket) or s.storage_backend != "s3",
            "prefix": s.intake_log_prefix, "pattern": s.log_key_pattern, "job": log_scan.snapshot(),
            "sim_allowed": log_scan.sim_allowed(s), "sim_prefix": log_scan.sim_prefix(s),
            "wrapper_prefix": wrapper_logs.prefix(), "wrapper_sim_prefix": wrapper_logs.sim_prefix()}


class WrapperPrefixIn(BaseModel):
    prefix: str = Field(..., max_length=200)


@router.put("/intake/fetch/wrapper-prefix")
def set_wrapper_prefix(body: WrapperPrefixIn, user: User = Depends(current_user)) -> dict:
    """Where the Genie wrapper's logs are in the log bucket (default Wrapper_logs/) – managers."""
    try:
        p = wrapper_logs.save_prefix(body.prefix, user.id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    with session_scope() as s:
        audit(s, user.id, "intake.wrapper_prefix", "intake", "", prefix=p)
    return {"wrapper_prefix": p}


@router.post("/intake/fetch/scan")
def fetch_scan(body: FetchIn) -> dict:
    try:
        d_from, d_to = log_scan.resolve_range(body.date_from, body.date_to)
        return log_scan.scan(d_from, d_to, body.bot, body.task, body.source)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001 – S3 / Genie Auth problems are shown on the page
        raise HTTPException(502, f"Scan failed: {type(e).__name__}: {str(e)[:300]}") from e


@router.post("/intake/fetch/process")
def fetch_process(body: FetchIn, user: User = Depends(current_user)) -> dict:
    try:
        d_from, d_to = log_scan.resolve_range(body.date_from, body.date_to)
        out = log_scan.start(d_from, d_to, body.bot, body.task, body.limit, user.id, body.recheck_no_error, body.source)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Processing could not start: {type(e).__name__}: {str(e)[:300]}") from e
    with session_scope() as s:
        audit(s, user.id, "intake.fetch", "intake", "", date_from=str(d_from), date_to=str(d_to),
              bot=body.bot or "", task=body.task or "", logs=out["total"], source=body.source)
    return out


@router.get("/intake/fetch/job")
def fetch_job() -> dict:
    return log_scan.snapshot()


# ── dependencies / outages ───────────────────────────────────────────────────────────
@router.get("/dependencies")
def dependencies() -> dict:
    k = get_knowledge(get_settings())
    with session_scope() as s:
        dis = [{"id": d.id, "dependency_id": d.dependency_id, "state": d.state, "source": d.source,
                "opened_at": d.opened_at, "recovered_at": d.recovered_at, "affected_runs": d.affected_runs,
                "note": d.note, "opened_by": d.opened_by, "user_message": d.user_message, "eta": d.eta}
               for d in s.scalars(select(DependencyIncident).order_by(DependencyIncident.id.desc()).limit(50))]
    return {"registry": [{"id": d.id, "name": d.name, "owner_team": d.owner_team, "used_by_bots": d.used_by_bots,
                          "also_requires_correlation": d.also_requires_correlation}
                         for d in k.dependencies.values()],
            "incidents": dis}


@router.post("/dependencies/{dep_id}/declare")
def declare(dep_id: str, body: DeclareIn, user: User = Depends(current_user)) -> dict:
    return declare_outage(dep_id, body, user)


@router.post("/dependency-incidents/{di_id}/recover")
def recover(di_id: int, user: User = Depends(current_user)) -> dict:
    return recover_outage(di_id, user)


# ── usage & rules ────────────────────────────────────────────────────────────────────
@router.get("/usage/summary")
def usage_summary(days: int = Query(7, ge=1, le=90)) -> dict:
    settings = get_settings()
    since = utcnow() - timedelta(days=days)
    with session_scope() as s:
        by_purpose = [{"purpose": p, "model": m, "calls": n, "tokens_in": ti or 0, "tokens_out": to or 0,
                       "cost_usd": round(c or 0, 4)}
                      for p, m, n, ti, to, c in s.execute(
                          select(TokenUsage.purpose, TokenUsage.model, func.count(), func.sum(TokenUsage.tokens_in),
                                 func.sum(TokenUsage.tokens_out), func.sum(TokenUsage.cost_usd))
                          .where(TokenUsage.at >= since).group_by(TokenUsage.purpose, TokenUsage.model))]
        by_source = dict(s.execute(select(Incident.source, func.count()).join(Run, Run.run_id == Incident.run_id)
                                   .where(Incident.created_at >= since, Run.origin != "replay")
                                   .group_by(Incident.source)).all())
        by_category = dict(s.execute(select(Incident.category, func.count()).join(Run, Run.run_id == Incident.run_id)
                                     .where(Incident.created_at >= since, Run.origin != "replay")
                                     .group_by(Incident.category)).all())
        live = (select(Incident).join(Run, Run.run_id == Incident.run_id)
                .where(Incident.created_at >= since, Run.origin != "replay"))
        outcomes: dict[str, dict[str, int]] = {}
        verdicts = {"correct": 0, "wrong": 0}
        for inc in s.scalars(live):
            res = inc.outcome.get("result") if inc.outcome else None
            if res in ("success", "failed"):
                outcomes.setdefault(inc.source, {"success": 0, "failed": 0})[res] += 1
            if inc.review_verdict in verdicts:
                verdicts[inc.review_verdict] += 1
    reviewed = verdicts["correct"] + verdicts["wrong"]
    return {"days": days, "llm_enabled": settings.llm_provider != "none", "llm_model": settings.llm_model,
            "fix_verification": outcomes,
            "review": {**verdicts, "accuracy": round(verdicts["correct"] / reviewed, 3) if reviewed else None},
            "daily_cap": settings.llm_daily_token_cap, "used_last_24h": tokens_used_today(),
            "price_in_per_1m": settings.llm_price_in_per_1m, "price_out_per_1m": settings.llm_price_out_per_1m,
            "by_purpose": by_purpose, "incidents_by_source": by_source, "incidents_by_category": by_category}


@router.get("/triage/rules")
def rules() -> dict:
    k = get_knowledge(get_settings())
    return {"rules": [{"id": r.id, "category": r.category, "title": r.title, "description": r.description,
                       "exception_types": r.exception_types,
                       "message_regex": r.match.get("message_regex", ""), "message_contains": r.match.get("message_contains", []),
                       "text_regex": r.match.get("text_regex", ""), "failure_type": r.failure_type,
                       "rerun_safe": r.rerun_safe, "dependency": r.dependency, "user_steps": r.user_steps}
                      for r in k.rules]}


@router.post("/triage/reload")
def reload_rules(user: User = Depends(current_user)) -> dict:
    try:
        k = get_knowledge(get_settings(), reload=True)
    except Exception as e:  # noqa: BLE001 – show YAML / regex errors to the admin
        raise HTTPException(400, f"Could not load rules: {e}") from e
    with session_scope() as s:
        audit(s, user.id, "triage.rules_reloaded", "rules", "", rules=len(k.rules))
    return {"rules": len(k.rules), "dependencies": len(k.dependencies)}



@router.get("/incidents/{incident_id}/l2-suggestion/estimate")
def l2_suggestion_estimate(incident_id: int) -> dict:
    from genie_ai import l2_suggest

    try:
        return l2_suggest.incident_estimate(incident_id)
    except l2_suggest.SuggestError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/incidents/{incident_id}/l2-suggestion")
def l2_suggestion(incident_id: int, force: bool = False, user: User = Depends(current_user)) -> dict:
    """The AI's fix / workaround suggestion for L2 (made automatically when an issue reaches L2; again on request)."""
    from genie_ai import l2_suggest

    try:
        return l2_suggest.suggest(incident_id, actor=user.id, force=force)
    except l2_suggest.SuggestError as e:
        raise HTTPException(400, str(e)) from e
