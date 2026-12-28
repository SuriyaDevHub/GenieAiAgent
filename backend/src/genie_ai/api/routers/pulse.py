"""Genie Pulse: the operations view – health, KPIs, incident journey, SLA, reruns, metrics, AI call record.

Read-only except the forced health check and the SLA targets. Nothing here calls the GPT or embedding models.
"""

from __future__ import annotations

import re
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, SecretStr
from sqlalchemy import case, func, select

from genie_ai import ai_log, health, sla, timezones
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
from genie_ai.triage.knowledge import get_knowledge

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
    """The one next step, who owns it, and where its button goes ("here" = the decision panel on this page)."""
    out = _next_text(inc, tr, jt, ki)
    st = inc.state
    if out["who"] == "L2":
        if ki is not None and ki.status != "dismissed" and st not in ("RESOLVED", "CLOSED"):
            out["action"] = {"label": f"Open KI-{ki.id}", "to": f"/incidents/known/{ki.id}"}
        elif st == "TICKET_RAISED" and (jt or tr):
            out["action"] = {"label": "Open the ticket", "jira": (tr.jira_key if tr else "") or (jt.key if jt else "")}
        else:
            out["action"] = {"label": "Decide below", "to": "here"}
    return out


def _next_text(inc: Incident, tr: TicketRequest | None, jt: JiraTicket | None, ki: KnownIssue | None = None) -> dict:
    st = inc.state
    if ki is not None and ki.status in ("regression", "closed_not_fixed") and st not in ("RESOLVED", "CLOSED"):
        return {"who": "L2", "text": f"Came back after {ki.jira_key} was closed – in Known issues, reopen it (a comment is "
                                     f"added; move it out of Done in Jira) or raise a new ticket linked to it."}
    if ki is not None and ki.status != "dismissed" and st not in ("RESOLVED", "CLOSED") and ki.status in (
            "proposed", "testing_failed", "ready_to_close", "l1_resolved", "reruns_ok"):
        return {"who": "L2", "text": f"Decided once for all its runs on KI-{ki.id} – open the known issue."}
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
            dd = timezones.day(at).isoformat()
            d = daily.setdefault(dd, {"date": dd, "total": 0, "by_source": {}})
            d["total"] += 1
            d["by_source"][src] = d["by_source"].get(src, 0) + 1
        cost: dict[str, dict] = {}
        for at, purpose, ti, to, c in s.execute(select(TokenUsage.at, TokenUsage.purpose, TokenUsage.tokens_in,
                                                       TokenUsage.tokens_out, TokenUsage.cost_usd)
                                                .where(TokenUsage.at >= since)):
            dd = timezones.day(at).isoformat()
            d = cost.setdefault(dd, {"date": dd, "tokens": 0, "cost_usd": 0.0,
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
    from genie_ai.kb import extract as fix_extract
    from genie_ai.triage import llm

    known = {"diagnosis": llm.SYSTEM_PROMPT, l2_suggest.PURPOSE: l2_suggest.SYSTEM, fix_extract.PURPOSE: fix_extract.SYSTEM,
             **ai_log.PROMPTS}
    prompts = [{"purpose": p, "version": ai_log.prompt_version(text), "text": text} for p, text in sorted(known.items())]
    return {"env": s.env, "version": s.app_version,
            "models": {"llm": s.llm_model, "embeddings": s.embedding_model,
                       "llm_max_input_tokens": s.llm_max_input_tokens, "llm_max_output_tokens": s.llm_max_output_tokens,
                       "llm_daily_token_cap": s.llm_daily_token_cap},
            "role_groups": s.role_groups, "settings": values, "prompts": prompts,
            "note": "Settings below are read-only: they change in .env / the service definition and need a restart. "
                    "Time zones are saved in the database and change straight away."}


# ---------------------------------------------------------------- command centre

ANSWER_GROUP = {"dependency": "outage", "known_issue": "known", "verified": "rule", "rule": "rule", "kb": "kb",
                "history": "kb", "ai_reuse": "ai", "ai": "ai"}
LEARN_ACTIONS = {
    "verified_answer.approved": "L2 approved an answer – reused for the same error at no AI cost",
    "ai_suggestion.approved": "A proven AI answer became a permanent rule",
    "kb.group.approved": "L2 approved a knowledge-base fix",
    "kb.index.activated": "A new knowledge-base index went live",
    "code_finding.updated": "L2 noted a cause / fix on a code finding or data warning",
}


def _pct_change(cur: float, prev: float) -> float | None:
    if not prev:
        return None
    return round((cur - prev) / prev * 100)


@router.get("/pulse/command-centre")
def command_centre(period: str = Query("7d", pattern="^(24h|7d|30d)$"), user: User = Depends(current_user)) -> dict:
    """Everything the Command Centre shows, from real data only (no AI calls). KPIs compare with the period before."""
    from genie_ai.db import CodeFinding, CodeFindingHit
    from genie_ai.db import TicketRequest as TR

    now = utcnow()
    span = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}[period]
    trend_days = 30 if period == "30d" else 7
    wk, wk2, d30 = now - span, now - 2 * span, now - timedelta(days=30)
    since = min(wk2, now - timedelta(days=trend_days))
    with session_scope() as s:
        rows = list(s.execute(select(Incident.id, Incident.created_at, Incident.source, Incident.category,
                                     Incident.state, Incident.closed_at, Incident.outcome)
                              .where(Incident.created_at >= since)))

        def aware(t):
            return t if t is None or t.tzinfo else t.replace(tzinfo=now.tzinfo)

        cur = [r for r in rows if aware(r.created_at) >= wk]
        prev = [r for r in rows if wk2 <= aware(r.created_at) < wk]
        trend_rows = [r for r in rows if aware(r.created_at) >= now - timedelta(days=trend_days)]

        def stats(xs):
            resolved = [r for r in xs if r.state in ("RESOLVED", "CLOSED") and r.closed_at]
            auto = [r for r in xs if r.state == "RESOLVED" and (r.outcome or {}).get("result") in ("success", "clean_run")]
            hours = [(aware(r.closed_at) - aware(r.created_at)).total_seconds() / 3600 for r in resolved]
            return {"intake": len(xs), "auto_resolved": len(auto),
                    "in_triage": sum(1 for r in xs if r.state == "DIAGNOSED"),
                    "l2": sum(1 for r in xs if r.state in L2_STATES),
                    "avg_hours": round(sum(hours) / len(hours), 1) if hours else None,
                    "rate": round(len(resolved) / len(xs) * 100) if xs else None}

        c, p = stats(cur), stats(prev)
        open_now = dict(s.execute(select(Incident.state, func.count(Incident.id))
                                  .where(Incident.state.in_(OPEN_STATES)).group_by(Incident.state)).all())
        kpis = [
            {"key": "intake", "label": "Incident intake", "value": c["intake"], "unit": "", "trend": _pct_change(c["intake"], p["intake"]),
             "good": "down", "to": "/incidents", "hint": f"Failed runs diagnosed in the last {period} (trend: vs the {period} before)"},
            {"key": "auto", "label": "Resolved by L1", "value": c["auto_resolved"], "unit": "",
             "trend": _pct_change(c["auto_resolved"], p["auto_resolved"]), "good": "up", "to": "/automation/reruns",
             "hint": f"Incidents of the last {period} fixed by the L1 resolution – the user's rerun worked"},
            {"key": "triage", "label": "In triage", "value": open_now.get("DIAGNOSED", 0), "unit": "", "trend": None,
             "good": "down", "to": "/incidents/review", "hint": "Diagnosed now, waiting for L2 to check the answer"},
            {"key": "l2", "label": "L2 escalations", "value": sum(open_now.get(x, 0) for x in L2_STATES), "unit": "",
             "trend": None, "good": "down", "to": "/tickets/sla", "hint": "Open now: rerun failed, ticket requested or with L2"},
            {"key": "mttr", "label": "Avg time to resolve", "value": c["avg_hours"], "unit": "h",
             "trend": _pct_change(c["avg_hours"] or 0, p["avg_hours"] or 0) if c["avg_hours"] is not None else None,
             "good": "down", "to": "/metrics", "hint": f"Average hours from diagnosis to resolved/closed, last {period}"},
            {"key": "rate", "label": "Resolution rate", "value": c["rate"], "unit": "%",
             "trend": (c["rate"] - p["rate"]) if c["rate"] is not None and p["rate"] is not None else None, "trend_unit": "pt",
             "good": "up", "to": "/metrics", "hint": f"Share of the last {period}'s incidents resolved or closed"},
        ]
        days = [timezones.day(now - timedelta(days=i)) for i in range(trend_days - 1, -1, -1)]
        trend = []
        for d in days:
            day_rows = [r for r in trend_rows if timezones.day(r.created_at) == d]
            g: dict[str, int] = {}
            for r in day_rows:
                k = ANSWER_GROUP.get(r.source, "none")
                g[k] = g.get(k, 0) + 1
            done = sum(1 for r in day_rows if r.state in ("RESOLVED", "CLOSED"))
            trend.append({"day": d.isoformat(), "total": len(day_rows), **g,
                          "resolved": sum(1 for r in rows if r.closed_at and timezones.day(r.closed_at) == d
                                          and r.state in ("RESOLVED", "CLOSED")),
                          "rate": round(done / len(day_rows) * 100) if day_rows else None})
        cats: dict[str, int] = {}
        for r in cur:
            cats[r.category] = cats.get(r.category, 0) + 1
        active = [{"id": i.id, "bot": i.bot, "task": i.task or "", "category": i.category, "state": i.state,
                   "title": (i.decision or {}).get("title", "") or i.error_message[:120], "created_at": i.created_at,
                   "known_issue_id": i.known_issue_id}
                  for i in s.scalars(select(Incident).where(Incident.state.in_(OPEN_STATES))
                                     .order_by(Incident.created_at.desc()).limit(8))]

        # ── recommended actions (rules only – no AI) ──
        actions: list[dict] = []

        def act(prio, tone, text, to, button):
            actions.append({"prio": prio, "tone": tone, "text": text, "to": to, "button": button})

        try:
            dep_names = {k: v.name for k, v in get_knowledge(get_settings()).dependencies.items()}
        except Exception:  # noqa: BLE001 – names are cosmetic
            dep_names = {}
        for d in s.scalars(select(DependencyIncident).where(DependencyIncident.state.in_(("OPEN", "SUSPECTED")))):
            act(1, "bad", f"{dep_names.get(d.dependency_id, d.dependency_id)} looks down – {d.affected_runs} run(s) affected. Confirm the outage so users get one notice.",
                "/incidents/outages", "Review outage")
        for k in s.scalars(select(KnownIssue).where(KnownIssue.status.in_(("regression", "testing_failed", "closed_not_fixed")))):
            act(1, "bad", f"KI-{k.id} {k.title[:60]} came back or failed testing – decide: reopen or raise a new ticket.",
                f"/incidents/known/{k.id}", "Decide")
        for k in s.scalars(select(KnownIssue).where(KnownIssue.status.in_(("l1_resolved", "reruns_ok", "ready_to_close")))):
            act(2, "good", f"KI-{k.id}: every affected user reran OK – close it{' and move ' + k.jira_key + ' to Done' if k.jira_key else ''}.",
                f"/incidents/known/{k.id}", "Close")
        proposed = list(s.scalars(select(KnownIssue).where(KnownIssue.status == "proposed").order_by(KnownIssue.last_seen.desc())))
        for k in proposed[:3]:
            act(3, "warn", f"KI-{k.id}: runs grouped as one issue ({k.title[:60]}) – confirm the grouping and the L1 resolution.",
                f"/incidents/known/{k.id}", "Confirm")
        n = int(s.scalar(select(func.count(TR.id)).where(TR.status.in_(("pending", "failed")))) or 0)
        if n:
            act(2, "warn", f"{n} ticket request(s) waiting for L2.", "/incidents/review", "Review")
        n = int(s.scalar(select(func.count(AiSuggestion.id)).where(AiSuggestion.status == "pending")) or 0)
        if n:
            act(3, "info", f"{n} AI answer(s) proven by a successful rerun – approve as a permanent rule (no AI cost next time).",
                "/incidents/suggestions", "Approve")
        board = sla.board(days=30)
        for t in board["tickets"]:
            if t["status_category"] != "done" and "breached" in (t["pickup"]["state"], t["update"]["state"]):
                act(1, "bad", f"{t['key']} has breached its SLA (pick-up 2 h / update 1 business day).", "/tickets/sla", "Open SLA")
            elif t["status_category"] != "done" and "at_risk" in (t["pickup"]["state"], t["update"]["state"]):
                act(2, "warn", f"{t['key']} is close to its SLA limit.", "/tickets/sla", "Open SLA")
        hits = dict(s.execute(select(CodeFindingHit.finding_id, func.count(CodeFindingHit.id))
                              .where(CodeFindingHit.seen_at >= wk).group_by(CodeFindingHit.finding_id)).all())
        findings = {f.id: f for f in s.scalars(select(CodeFinding).where(CodeFinding.id.in_(list(hits) or [0])))}
        for fid, cnt in sorted(hits.items(), key=lambda x: -x[1]):
            f = findings.get(fid)
            if f and (f.kind or "code") == "data" and not f.l2_fix and cnt >= 3 and f.status != "ignored":
                act(3, "warn", f"Data warning seen in {cnt} runs this week ({f.message[:60]}) – add guidance for users.",
                    f"/incidents/data-warnings/{f.id}", "Add guidance")
        n_new = int(s.scalar(select(func.count(CodeFinding.id)).where(CodeFinding.status == "new",
                                                                      (CodeFinding.kind == "code") | CodeFinding.kind.is_(None))) or 0)
        if n_new:
            act(4, "info", f"{n_new} new code finding(s) for the developers to look at.", "/incidents/code-findings", "Review")
        actions.sort(key=lambda a: a["prio"])

        # ── automation opportunities (repeat problems worth a permanent fix) ──
        opp: list[dict] = []
        ki_counts = dict(s.execute(select(Incident.known_issue_id, func.count(Incident.id))
                                   .where(Incident.created_at >= d30, Incident.known_issue_id.is_not(None))
                                   .group_by(Incident.known_issue_id)).all())
        kis = {k.id: k for k in s.scalars(select(KnownIssue).where(KnownIssue.id.in_(list(ki_counts) or [0])))}
        for kid, cnt in sorted(ki_counts.items(), key=lambda x: -x[1])[:3]:
            k = kis.get(kid)
            if k and cnt >= 2:
                opp.append({"kind": "Known issue", "ref": f"KI-{k.id}", "title": k.title[:90], "count": cnt,
                            "idea": "Repeats – a bot change (retry, check, clearer message) would stop it", "to": f"/incidents/known/{k.id}"})
        hits30 = dict(s.execute(select(CodeFindingHit.finding_id, func.count(CodeFindingHit.id))
                                .where(CodeFindingHit.seen_at >= d30).group_by(CodeFindingHit.finding_id)).all())
        f30 = {f.id: f for f in s.scalars(select(CodeFinding).where(CodeFinding.id.in_(list(hits30) or [0])))}
        for fid, cnt in sorted(hits30.items(), key=lambda x: -x[1])[:6]:
            f = f30.get(fid)
            if not f or f.status in ("fixed", "ignored") or cnt < 2:
                continue
            data = (f.kind or "code") == "data"
            opp.append({"kind": "Data warning" if data else "Code finding", "ref": f"{'DW' if data else 'CF'}-{f.id}",
                        "title": f.message[:90], "count": cnt,
                        "idea": "Validate the input file before the run starts" if data else "Fix in the bot code",
                        "to": f"/incidents/{'data-warnings' if data else 'code-findings'}/{f.id}"})
        opp.sort(key=lambda o: -o["count"])

        learn = [{"at": a.at, "text": LEARN_ACTIONS[a.action], "by": a.actor}
                 for a in s.scalars(select(AuditLog).where(AuditLog.action.in_(list(LEARN_ACTIONS)))
                                    .order_by(AuditLog.at.desc()).limit(6))]
        ai_today = s.execute(select(func.count(AiCall.id), func.coalesce(func.avg(AiCall.latency_ms), 0),
                                    func.coalesce(func.sum(AiCall.tokens_in + AiCall.tokens_out), 0))
                             .where(AiCall.at >= now - timedelta(hours=24))).one()
        ai_failed = int(s.scalar(select(func.count(AiCall.id)).where(AiCall.at >= now - timedelta(hours=24),
                                                                    AiCall.ok.is_(False))) or 0)
        cost = float(s.scalar(select(func.coalesce(func.sum(TokenUsage.cost_usd), 0.0))
                              .where(TokenUsage.at >= now - timedelta(hours=24))) or 0)
        # ── Genie Pulse stages: how each step of the pipeline did in the period (real counts, not "agents") ──
        n_cur = len(cur)
        answered = sum(1 for r in cur if r.source not in ("none", ""))
        by_kb = sum(1 for r in cur if r.source in ("kb", "history"))
        ai_rows = s.execute(select(func.count(AiCall.id), func.coalesce(func.sum(case((AiCall.ok.is_(True), 1), else_=0)), 0))
                            .where(AiCall.at >= wk)).one()
        mails = dict(s.execute(select(Notification.status, func.count(Notification.id))
                               .where(Notification.created_at >= wk).group_by(Notification.status)).all())
    sent, failed_m = int(mails.get("sent", 0)), int(mails.get("failed", 0))

    def pct(a, b):
        return round(a / b * 100) if b else None

    def tone(p, good=90, warn=70):
        return "off" if p is None else "ok" if p >= good else "warn" if p >= warn else "down"

    stages = [
        {"key": "intake", "label": "Intake", "detail": f"{n_cur} failed run(s) read and masked", "rate": 100 if n_cur else None,
         "status": "ok" if n_cur else "off"},
        {"key": "triage", "label": "Triage", "detail": f"{answered} of {n_cur} answered without a person",
         "rate": pct(answered, n_cur), "status": tone(pct(answered, n_cur), 80, 50)},
        {"key": "kb", "label": "Knowledge match", "detail": f"{by_kb} answered from past Jira fixes", "rate": pct(by_kb, n_cur),
         "status": "ok" if n_cur else "off"},
        {"key": "ai", "label": "AI diagnosis", "detail": f"{int(ai_rows[1])} of {int(ai_rows[0])} AI call(s) succeeded",
         "rate": pct(int(ai_rows[1]), int(ai_rows[0])), "status": tone(pct(int(ai_rows[1]), int(ai_rows[0])))},
        {"key": "notify", "label": "Notifications", "detail": f"{sent} e-mail(s) sent, {failed_m} failed",
         "rate": pct(sent, sent + failed_m), "status": tone(pct(sent, sent + failed_m))},
    ]
    snap = health.snapshot()
    st = {i["name"]: i["status"] for i in snap.get("components", []) + snap.get("connections", [])}
    sv = get_settings()

    def worst(*names):
        xs = [st.get(n, "unknown") for n in names]
        for level in ("down", "warn", "ok", "off"):
            if level in xs:
                return level
        return "unknown"

    pipeline = [
        {"key": "desktops", "label": "User desktops", "sub": "Genie Bot tasks", "status": "ok"},
        {"key": "guard", "label": "GenieGuard", "sub": "not built yet", "status": "planned"},
        {"key": "s3", "label": "AWS S3", "sub": "bot logs · service bucket", "status": worst("s3_logs", "s3_service")},
        {"key": "pulse", "label": "Genie Pulse", "sub": "mask → triage → decide",
         "status": worst("intake_poller", "worker", "masker", "triage", "kb_index", "outbox")},
    ]
    outputs = [
        {"key": "jira", "label": "Jira", "sub": "tickets", "status": st.get("jira", "unknown") if sv.jira_enabled else "off"},
        {"key": "email", "label": "Exchange", "sub": "emails", "status": st.get("email", "unknown")},
        {"key": "ai", "label": "AI platform", "sub": "GPT · embeddings", "status": worst("ai_signin", "llm", "embeddings")},
        {"key": "auth", "label": "Genie Auth / SSO", "sub": "passkeys · sign-in", "status": worst("genie_auth", "sso")},
    ]
    return {"kpis": kpis, "trend": trend, "categories": [{"category": k, "count": v} for k, v in
                                                          sorted(cats.items(), key=lambda x: -x[1])],
            "active": active, "actions": actions[:8], "opportunities": opp[:6], "learnings": learn,
            "sla": board["summary"] | {"targets": board["targets"]},
            "ai": {"calls": int(ai_today[0]), "avg_latency_ms": round(float(ai_today[1] or 0)), "tokens": int(ai_today[2] or 0),
                   "failed": ai_failed, "cost_usd": round(cost, 4)},
            "pipeline": pipeline, "outputs": outputs, "stages": stages, "period": period,
            "service": snap.get("service", "unknown"), "dependencies": snap.get("dependencies", "unknown")}


@router.get("/pulse/time-zones")
def get_time_zones() -> dict:
    """Team zone (Jira, team e-mails, SLA business days) and each bot's default PC zone. Everyone can read it."""
    return {**timezones.settings(), "choices": timezones.CHOICES}


@router.put("/pulse/time-zones")
def put_time_zones(body: dict, user: User = Depends(current_user)) -> dict:
    try:
        return timezones.save(body, user.id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
