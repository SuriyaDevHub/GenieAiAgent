"""Genie Pulse: the operations view – health, KPIs, incident journey, SLA, reruns, metrics, AI call record.

Read-only except the forced health check and the SLA targets. Nothing here calls the GPT or embedding models.
"""

from __future__ import annotations

import re
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, SecretStr
from sqlalchemy import func, select

from genie_ai import ai_log, health, sla
from genie_ai.api.deps import User, current_user, sees_user_ids
from genie_ai.config import get_settings
from genie_ai.db import (
    AiCall,
    AiSuggestion,
    AuditLog,
    DependencyIncident,
    Incident,
    IntakeObject,
    JiraTicket,
    KnownIssue,
    Notification,
    Run,
    TicketRequest,
    TokenUsage,
    audit,
    session_scope,
    utcnow,
)
from genie_ai.intake.processor import ANSWERED_BY, answered_by

router = APIRouter(tags=["pulse"])

OPEN_STATES = ("DIAGNOSED", "AWAITING_RERUN", "FIX_FAILED", "TICKET_REQUESTED", "TICKET_RAISED", "TICKET_RESOLVED")
L2_STATES = ("FIX_FAILED", "TICKET_REQUESTED", "TICKET_RAISED")
AUTO_SOURCES = ("dependency", "known_issue", "verified", "rule", "kb", "history", "ai_reuse", "ai")


# ---------------------------------------------------------------- health

@router.get("/pulse/health")
def health_overview() -> dict:
    health.run_checks()  # at most every 5 minutes; cheap checks only, never the GPT or embedding models
    return health.snapshot()


@router.post("/pulse/health/check")
def health_check_now(user: User = Depends(current_user)) -> dict:
    health.run_checks(force=True)
    with session_scope() as s:
        audit(s, user.id, "health.checked", "health", "all")
    return health.snapshot()


# ---------------------------------------------------------------- overview (Command Centre)

@router.get("/pulse/overview")
def overview() -> dict:
    now = utcnow()
    day = now - timedelta(hours=24)
    with session_scope() as s:
        def n(q):
            return int(s.scalar(q) or 0)

        inc = select(func.count(Incident.id))
        logs_24h = n(select(func.count()).select_from(IntakeObject).where(IntakeObject.updated_at >= day))
        incidents_24h = n(inc.where(Incident.created_at >= day))
        by_source = dict(s.execute(select(Incident.source, func.count(Incident.id))
                                   .where(Incident.created_at >= day).group_by(Incident.source)).all())
        states = dict(s.execute(select(Incident.state, func.count(Incident.id))
                                .where(Incident.state.in_(OPEN_STATES)).group_by(Incident.state)).all())
        resolved_24h = n(inc.where(Incident.state == "RESOLVED",
                                   func.coalesce(Incident.closed_at, Incident.updated_at) >= day))
        outages = n(select(func.count(DependencyIncident.id)).where(DependencyIncident.state.in_(("OPEN", "SUSPECTED"))))
        ki_open = n(select(func.count(KnownIssue.id)).where(KnownIssue.status.in_(("proposed", "confirmed"))))
        pending_suggestions = n(select(func.count(AiSuggestion.id)).where(AiSuggestion.status == "pending"))
        pending_tickets = n(select(func.count(TicketRequest.id)).where(TicketRequest.status.in_(("pending", "failed"))))
        tok, cost, calls = s.execute(select(func.coalesce(func.sum(TokenUsage.tokens_in + TokenUsage.tokens_out), 0),
                                            func.coalesce(func.sum(TokenUsage.cost_usd), 0.0),
                                            func.count(TokenUsage.id)).where(TokenUsage.at >= day)).one()
        masked = 0
        blocked = {"injection": 0, "leak": 0}
        for (ev,) in s.execute(select(Incident.evidence).where(Incident.created_at >= day)):
            for step in (ev or {}).get("pipeline", []):
                if step.get("step") == "mask":
                    m = re.match(r"(\d+)", step.get("detail", ""))
                    masked += int(m.group(1)) if m else 0
                if step.get("step") == "safety" and step.get("status") == "blocked":
                    blocked["injection" if "injection" in step.get("detail", "") else "leak"] += 1
    board = sla.board(days=30)["summary"]
    snap = health.snapshot()
    auto = sum(v for k, v in by_source.items() if k in AUTO_SOURCES)
    return {
        "kpis": {"logs_24h": logs_24h, "incidents_24h": incidents_24h,
                 "awaiting_triage": states.get("DIAGNOSED", 0), "awaiting_rerun": states.get("AWAITING_RERUN", 0),
                 "l2_escalations": sum(states.get(x, 0) for x in L2_STATES), "outages": outages,
                 "known_issues_open": ki_open, "resolved_24h": resolved_24h,
                 "answered_automatically_pct": round(auto / incidents_24h * 100) if incidents_24h else None,
                 "sla_at_risk": board["at_risk"], "sla_breached": board["breached"],
                 "tokens_24h": int(tok), "cost_24h_usd": round(float(cost), 4), "ai_calls_24h": int(calls)},
        "answered_by_24h": [{"source": k, "label": ANSWERED_BY.get(k, k), "count": v}
                            for k, v in sorted(by_source.items(), key=lambda x: -x[1])],
        "open_by_state": states,
        "safety": {"masked_items_24h": masked, "injection_blocked_24h": blocked["injection"],
                   "leak_blocked_24h": blocked["leak"], "awaiting_l2_approval": pending_suggestions + pending_tickets},
        "health": {"service": snap["service"], "dependencies": snap["dependencies"], "degraded": snap["degraded"]},
    }


# ---------------------------------------------------------------- incident journey

AUDIT_LABEL = {
    "incident.diagnosed": ("diagnose", "Diagnosed"), "incident.decided": ("l2", "L2 decision"),
    "incident.reviewed": ("l2", "L2 review"), "incident.closed": ("close", "Closed by L2"),
    "incident.outcome": ("rerun", "Rerun result"), "incident.l2_suggestion": ("ai", "AI suggestion for L2"),
    "ticket.requested": ("ticket", "Ticket requested"), "ai_suggestion.created": ("learn", "Rule suggestion created"),
    "known_issue.incident_moved": ("ki", "Moved to another known issue"), "incident.repair": ("system", "Corrected"),
}
OUTCOME_LABEL = {"success": "Rerun succeeded", "failed": "Rerun failed again", "clean_run": "Task ran cleanly",
                 "expired": "No rerun within the waiting time"}


def _who(actor: str, show_ids: bool) -> str:
    if actor in ("system", "genie-ai", "") or show_ids:
        return actor or "system"
    return "user" if actor.isdigit() else actor


def _next_action(inc: Incident, tr: TicketRequest | None, jt: JiraTicket | None, ki: KnownIssue | None = None) -> dict:
    st = inc.state
    if ki is not None and ki.status in ("regression", "closed_not_fixed") and st not in ("RESOLVED", "CLOSED"):
        return {"who": "L2", "text": f"Came back after {ki.jira_key} was closed – in Known issues, reopen it (a comment is "
                                     f"added; move it out of Done in Jira) or raise a new ticket linked to it."}
    if st == "DIAGNOSED":
        if inc.source == "none":
            return {"who": "L2", "text": "No confident answer – review the evidence and decide (advice, known issue or ticket)."}
        if inc.category in ("BOT_DEFECT", "UNKNOWN"):
            return {"who": "L2", "text": "Likely a bot defect – confirm the answer, then raise a ticket or attach it to a known issue."}
        return {"who": "L2", "text": "Check the answer and confirm it, or correct it, so the user is told."}
    if st == "AWAITING_RERUN":
        return {"who": "User", "text": "Waiting for the user to rerun the task. A failed rerun brings it back to L2."}
    if st == "FIX_FAILED":
        return {"who": "L2", "text": "The advice did not fix it – raise a ticket or attach it to a known issue."}
    if st == "TICKET_REQUESTED":
        return {"who": "L2", "text": "Ticket request waiting – create it in Jira (or link an existing one)."}
    if st == "TICKET_RAISED":
        key = (tr.jira_key if tr else "") or (jt.key if jt else "")
        if jt and not jt.picked_at:
            return {"who": "L2", "text": f"{key}: pick up the ticket (assign it) – SLA 2 hours."}
        return {"who": "L2", "text": f"{key}: fix and fill in L2 RCA / L2 Resolution, then move it to Done."}
    if st == "TICKET_RESOLVED":
        return {"who": "User", "text": "Fix released – waiting for the user's rerun to confirm it."}
    return {"who": "", "text": "Nothing to do – the incident is finished."}


@router.get("/incidents/{incident_id}/journey")
def journey(incident_id: int, user: User = Depends(current_user)) -> dict:
    show = sees_user_ids(user)
    with session_scope() as s:
        inc = s.get(Incident, incident_id)
        if inc is None:
            raise HTTPException(404, "Incident not found")
        run = s.get(Run, inc.run_id)
        tr = s.scalar(select(TicketRequest).where(TicketRequest.incident_id == inc.id))
        key = (tr.jira_key if tr else "") or ""
        ki = s.get(KnownIssue, inc.known_issue_id) if inc.known_issue_id else None
        if not key and ki and ki.jira_key:
            key = ki.jira_key
        jt = s.get(JiraTicket, key) if key else None
        events: list[dict] = []
        if run and run.started_at:
            events.append({"at": run.started_at, "stage": "run", "title": "Bot run started",
                           "detail": " · ".join(x for x in (run.bot, run.task or "", run.mode) if x), "actor": "bot"})
        pipeline = (inc.evidence or {}).get("pipeline") or []
        if not pipeline:  # incidents processed before the journey was recorded
            pipeline = [{"step": "decision", "label": "Decision", "status": "ok" if inc.source != "none" else "warn",
                         "detail": f"{answered_by(inc.source, (inc.decision or {}).get('kb_key', ''))} · {inc.category}"}]
            pipeline[:0] = [{"step": "triage", "label": "Check", "status": "info", "detail": t}
                            for t in (inc.decision or {}).get("trace", [])]
        events.append({"at": inc.created_at.isoformat(), "stage": "diagnose", "title": "Log received and diagnosed",
                       "detail": f"{answered_by(inc.source, (inc.decision or {}).get('kb_key', ''))} · {inc.category}"
                                 f" · {inc.duration_ms} ms", "actor": "genie-ai"})
        for a in s.scalars(select(AuditLog).where(AuditLog.entity == "incident", AuditLog.entity_id == str(inc.id))
                           .order_by(AuditLog.at)):
            if a.action == "incident.diagnosed":
                continue
            stage, title = AUDIT_LABEL.get(a.action, ("other", a.action))
            d = a.details or {}
            detail = " · ".join(f"{k} {v}" for k, v in d.items() if k in ("decision", "verdict", "result", "reason",
                                                                          "urgency", "source") and v)
            events.append({"at": a.at.isoformat(), "stage": stage, "title": title, "detail": detail,
                           "actor": _who(a.actor, show)})
        if tr:
            events.append({"at": tr.submitted_at.isoformat(), "stage": "ticket",
                           "title": "Ticket request " + ("from the user" if tr.source == "user" else "(automatic)"),
                           "detail": f"urgency {tr.urgency} · {tr.status}", "actor": _who(tr.user_id, show)})
        if jt:
            events.append({"at": jt.created_at.isoformat(), "stage": "jira", "title": f"Jira {jt.key} created",
                           "detail": jt.summary, "actor": "genie-ai", "jira_key": jt.key})
            if jt.picked_at:
                events.append({"at": jt.picked_at.isoformat(), "stage": "jira", "title": f"{jt.key} picked up",
                               "detail": jt.assignee or jt.status, "actor": "L2", "jira_key": jt.key})
            if jt.done_at:
                events.append({"at": jt.done_at.isoformat(), "stage": "jira", "title": f"{jt.key} done",
                               "detail": jt.resolution, "actor": "L2", "jira_key": jt.key})
        for nrow in s.scalars(select(Notification).where(Notification.incident_id == inc.id).order_by(Notification.id)):
            to = sorted({"Genie team" if t == "prod_support" else "user" if t.startswith("user:") else
                         "system owner" if t.startswith("owner:") else "address" for t in (nrow.targets or [])})
            events.append({"at": (nrow.sent_at or nrow.created_at).isoformat(), "stage": "email",
                           "title": "Email " + {"sent": "sent", "logged": "logged", "failed": "failed"}.get(
                               nrow.status, "preview only" if nrow.status in ("skipped", "suppressed", "preview")
                               else nrow.status),
                           "detail": f"{nrow.subject} → {', '.join(to)}", "actor": "genie-ai"})
        if inc.outcome and inc.outcome.get("at"):
            r = inc.outcome.get("result", "")
            events.append({"at": inc.outcome["at"], "stage": "rerun", "title": OUTCOME_LABEL.get(r, r),
                           "detail": inc.outcome.get("trigger", ""), "actor": "user"})
        if inc.closed_at:
            events.append({"at": inc.closed_at.isoformat(), "stage": "close", "title": "Closed",
                           "detail": inc.closed_reason, "actor": "genie-ai"})
        events.sort(key=lambda e: str(e["at"]))
        ai_calls = [{"id": c.id, "at": c.at.isoformat(), "purpose": c.purpose, "model": c.model, "ok": c.ok,
                     "tokens": c.tokens_in + c.tokens_out, "cost_usd": c.cost_usd, "latency_ms": c.latency_ms}
                    for c in s.scalars(select(AiCall).where(AiCall.incident_id == inc.id).order_by(AiCall.at))]
        return {"incident_id": inc.id, "run_id": inc.run_id, "state": inc.state, "pipeline": pipeline,
                "events": events, "next_action": _next_action(inc, tr, jt, ki), "ai_calls": ai_calls,
                "sla": sla.evaluate(jt, sla.targets()) if jt else None}


# ---------------------------------------------------------------- tickets & SLA

class SlaIn(BaseModel):
    pickup_hours: float | None = None
    update_business_days: int | None = None
    at_risk_pct: int | None = None


@router.get("/pulse/sla")
def sla_board(days: int = Query(30, ge=1, le=180)) -> dict:
    return sla.board(days)


@router.put("/pulse/sla/targets")
def sla_targets(body: SlaIn, user: User = Depends(current_user)) -> dict:
    try:
        return sla.set_targets(body.model_dump(), user.id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


# ---------------------------------------------------------------- automation & rerun

@router.get("/pulse/reruns")
def reruns(user: User = Depends(current_user)) -> dict:
    show = sees_user_ids(user)
    now = utcnow()
    with session_scope() as s:
        rows = s.execute(select(Incident, Run).join(Run, Run.run_id == Incident.run_id)
                         .where(Incident.state.in_(("AWAITING_RERUN", "TICKET_RESOLVED")))
                         .order_by(Incident.updated_at.desc()).limit(200)).all()
        waiting = [{"id": i.id, "bot": i.bot, "task": i.task or "", "state": i.state, "category": i.category,
                    "answered_by": answered_by(i.source, (i.decision or {}).get("kb_key", "")),
                    "user_id": r.user_id if show else "", "since": (i.wait_from or i.updated_at).isoformat(),
                    "hours_waiting": round(((now - (i.wait_from or i.updated_at).replace(
                        tzinfo=now.tzinfo)).total_seconds()) / 3600, 1)} for i, r in rows]
        since = now - timedelta(days=30)
        results = dict(s.execute(select(func.json_extract(Incident.outcome, "$.result"), func.count(Incident.id))
                                 .where(Incident.updated_at >= since)
                                 .group_by(func.json_extract(Incident.outcome, "$.result"))).all()) \
            if s.bind.dialect.name == "sqlite" else {}
        if s.bind.dialect.name != "sqlite":  # SQL Server: count in Python (JSON functions differ)
            for (o,) in s.execute(select(Incident.outcome).where(Incident.updated_at >= since)):
                r = (o or {}).get("result")
                if r:
                    results[r] = results.get(r, 0) + 1
        blocked = s.execute(select(Incident, Run).join(Run, Run.run_id == Incident.run_id)
                            .where(Run.write_step_reached.is_(True), Incident.created_at >= since)
                            .order_by(Incident.created_at.desc()).limit(50)).all()
        write_blocks = [{"id": i.id, "bot": i.bot, "task": i.task or "", "last_step": r.last_step[:200],
                         "at": i.created_at.isoformat()} for i, r in blocked]
    results.pop(None, None)
    return {"waiting": waiting, "results_30d": results, "write_step_blocks": write_blocks,
            "note": "Reruns are started by the user (or GenieGuard once it exists). Auto-rerun is never offered "
                    "after a write step was reached."}


# ---------------------------------------------------------------- metrics

@router.get("/pulse/metrics")
def metrics(days: int = Query(14, ge=1, le=90)) -> dict:
    since = utcnow() - timedelta(days=days)
    with session_scope() as s:
        daily: dict[str, dict] = {}
        for at, src in s.execute(select(Incident.created_at, Incident.source).where(Incident.created_at >= since)):
            d = daily.setdefault(at.date().isoformat(), {"date": at.date().isoformat(), "total": 0, "by_source": {}})
            d["total"] += 1
            d["by_source"][src] = d["by_source"].get(src, 0) + 1
        cost: dict[str, dict] = {}
        for at, purpose, ti, to, c in s.execute(select(TokenUsage.at, TokenUsage.purpose, TokenUsage.tokens_in,
                                                       TokenUsage.tokens_out, TokenUsage.cost_usd)
                                                .where(TokenUsage.at >= since)):
            d = cost.setdefault(at.date().isoformat(), {"date": at.date().isoformat(), "tokens": 0, "cost_usd": 0.0,
                                                        "by_purpose": {}})
            d["tokens"] += (ti or 0) + (to or 0)
            d["cost_usd"] += c or 0
            d["by_purpose"][purpose] = round(d["by_purpose"].get(purpose, 0) + (c or 0), 5)
        cats = dict(s.execute(select(Incident.category, func.count(Incident.id)).where(Incident.created_at >= since)
                              .group_by(Incident.category)).all())
        tasks = s.execute(select(Incident.bot, Incident.task, func.count(Incident.id)).where(Incident.created_at >= since)
                          .group_by(Incident.bot, Incident.task).order_by(func.count(Incident.id).desc()).limit(10)).all()
    for d in cost.values():
        d["cost_usd"] = round(d["cost_usd"], 4)
    return {"days": days, "daily": sorted(daily.values(), key=lambda x: x["date"]),
            "cost": sorted(cost.values(), key=lambda x: x["date"]),
            "by_category": [{"category": k, "count": v} for k, v in sorted(cats.items(), key=lambda x: -x[1])],
            "top_tasks": [{"bot": b, "task": t or "", "count": n} for b, t, n in tasks],
            "source_labels": ANSWERED_BY}


# ---------------------------------------------------------------- AI call record (managers)

@router.get("/pulse/ai-calls")
def ai_calls(purpose: str = "", incident_id: int | None = None, run_id: str = "", ok: bool | None = None,
             limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)) -> dict:
    with session_scope() as s:
        q = select(AiCall)
        if purpose:
            q = q.where(AiCall.purpose == purpose)
        if incident_id:
            q = q.where(AiCall.incident_id == incident_id)
        if run_id:
            q = q.where(AiCall.run_id == run_id)
        if ok is not None:
            q = q.where(AiCall.ok.is_(ok))
        total = s.scalar(select(func.count()).select_from(q.subquery()))
        rows = s.scalars(q.order_by(AiCall.at.desc()).limit(limit).offset(offset)).all()
        items = [{"id": c.id, "at": c.at.isoformat(), "purpose": c.purpose, "model": c.model, "run_id": c.run_id,
                  "incident_id": c.incident_id, "ref": c.ref, "prompt_version": c.prompt_version, "ok": c.ok,
                  "error": c.error, "tokens_in": c.tokens_in, "tokens_out": c.tokens_out, "cost_usd": c.cost_usd,
                  "latency_ms": c.latency_ms} for c in rows]
    return {"total": total, "items": items, "retention_days": ai_log.RETENTION_DAYS}


@router.get("/pulse/ai-calls/{call_id}")
def ai_call(call_id: int, user: User = Depends(current_user)) -> dict:
    with session_scope() as s:
        c = s.get(AiCall, call_id)
        if c is None:
            raise HTTPException(404, "AI call not found (older than 90 days?)")
        audit(s, user.id, "ai_call.viewed", "ai_call", str(c.id))  # who looked at what the AI was asked
        return {"id": c.id, "at": c.at.isoformat(), "purpose": c.purpose, "model": c.model, "run_id": c.run_id,
                "incident_id": c.incident_id, "ref": c.ref, "prompt_version": c.prompt_version,
                "system_prompt": c.system_prompt, "prompt": c.prompt, "answer": c.answer, "ok": c.ok,
                "error": c.error, "tokens_in": c.tokens_in, "tokens_out": c.tokens_out, "cost_usd": c.cost_usd,
                "latency_ms": c.latency_ms}


# ---------------------------------------------------------------- platform (read-only, managers)

SENSITIVE = re.compile(r"(password|secret|token|key_id|access_key|passkey|psid|cookie)", re.I)


@router.get("/pulse/platform")
def platform() -> dict:
    s = get_settings()
    from_vault = set(s.passkey_map())
    values = []
    for name, v in s.model_dump().items():
        raw = getattr(s, name, None)
        if isinstance(raw, SecretStr) or (raw is None and SENSITIVE.search(name)):
            shown = "•••• set" if raw is not None else "not set"
        elif name in from_vault:
            shown = "(from Genie Auth passkey)"
        elif name == "passkeys":
            shown = {k: "(passkey)" for k in (v or {})}
        elif SENSITIVE.search(name) and isinstance(v, str) and v and "url" not in name:
            shown = "•••• set"
        else:
            shown = v if isinstance(v, (str, int, float, bool, list, dict)) or v is None else str(v)
        values.append({"name": name, "env": "GENIE_" + name.upper(), "value": shown})
    from genie_ai import l2_suggest
    from genie_ai.kb import fix_extract
    from genie_ai.triage import llm

    known = {"diagnosis": llm.SYSTEM_PROMPT, l2_suggest.PURPOSE: l2_suggest.SYSTEM, fix_extract.PURPOSE: fix_extract.SYSTEM,
             fix_extract.PURPOSE + " (root cause only)": fix_extract.CAUSE_SYSTEM, **ai_log.PROMPTS}
    prompts = [{"purpose": p, "version": ai_log.prompt_version(text), "text": text} for p, text in sorted(known.items())]
    return {"env": s.env, "version": s.app_version,
            "models": {"llm": s.llm_model, "embeddings": s.embedding_model,
                       "llm_max_input_tokens": s.llm_max_input_tokens, "llm_max_output_tokens": s.llm_max_output_tokens,
                       "llm_daily_token_cap": s.llm_daily_token_cap},
            "role_groups": s.role_groups, "settings": values, "prompts": prompts,
            "note": "Read-only. Settings change in .env / the service definition and need a restart."}
