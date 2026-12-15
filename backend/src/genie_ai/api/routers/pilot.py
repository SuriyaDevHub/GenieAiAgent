"""W6 pilot: runtime controls, go-live readiness checks and sign-offs, daily report, CSV export."""

from __future__ import annotations

import csv
import io
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from genie_ai import pilot
from genie_ai.api.deps import User, current_user
from genie_ai.config import get_settings
from genie_ai.contracts import IntegrationError
from genie_ai.db import (
    Incident,
    IntakeObject,
    Run,
    Signoff,
    TicketRequest,
    VerifiedAnswer,
    audit,
    session_scope,
    utcnow,
)

router = APIRouter(tags=["pilot"])

# Manual go-live checks: things software cannot verify (TECHNICAL_WORKFLOW / GUARDRAILS / POC_PREREQUISITES).
SIGNOFFS = [
    ("guardrails", "InfoSec", "Guardrails checklist (GUARDRAILS.md) signed off"),
    ("masking_review", "InfoSec", "Masking reviewed on 20 real tickets and 20 real pilot logs – no leaks"),
    ("ai_platform_approval", "InfoSec", "AI platform approved for masked log data"),
    ("write_steps", "Genie team", "Write-step log messages for the pilot task confirmed"),
    ("wrapper", "Genie team", "Wrapper change deployed: pilot task starts through GenieGuard"),
    ("geniguard_signed", "Desktop team", "GenieGuard signed / allow-listed by antivirus on pilot machines"),
    ("s3_keys", "Genie team", "S3 keys for GenieGuard limited to incidents/ and status/"),
    ("users_briefed", "Prod Support", "Pilot users briefed (what they will see, how to give feedback)"),
    ("l2_rota", "Prod Support", "Daily review rota agreed (who reviews the queue, by when)"),
    ("rollback_tested", "Prod Support", "Rollback tested: shadow mode, kill switches, GenieGuard pass-through"),
]


# ── controls ──────────────────────────────────────────────────────────────────────────
@router.get("/pilot/controls")
def get_controls() -> dict:
    return {"values": pilot.controls(), "descriptions": pilot.CONTROLS}


class ControlIn(BaseModel):
    value: bool | str


@router.put("/pilot/controls/{key}")
def put_control(key: str, body: ControlIn, user: User = Depends(current_user)) -> dict:
    try:
        return {"values": pilot.set_control(key, body.value, user.id)}
    except KeyError:
        raise HTTPException(404, "Unknown control") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


# ── readiness ─────────────────────────────────────────────────────────────────────────
def _c(group: str, label: str, status: str, detail: str = "") -> dict:
    return {"group": group, "label": label, "status": status, "detail": detail}


def readiness(live: bool = False) -> list[dict]:
    """status: ok | warn | fail. live=True also calls Jira, the AI platform, Entra and the directory."""
    s = get_settings()
    out: list[dict] = []
    try:
        s.safety_check()
        out.append(_c("Service", f"Environment {s.env.upper()} configuration is consistent", "ok"))
    except RuntimeError as e:
        out.append(_c("Service", "Environment configuration", "fail", str(e)))
    out.append(_c("Service", "Database", "ok" if "sqlite" not in s.database_url else ("warn" if s.env == "dev" else "fail"),
                  "SQL Server" if "sqlite" not in s.database_url else "SQLite – development only"))
    try:
        from genie_ai.connectors.storage import get_store

        store = get_store(s)
        store.list("status/")
        out.append(_c("Service", "S3 mailbox reachable", "ok", f"{s.storage_backend} {s.s3_bucket}{'/' + s.s3_prefix if s.s3_prefix else ''}"))
        out.append(_c("Service", "Outage / pilot status file published", "ok" if store.exists("status/dependencies.json") else "warn",
                      "status/dependencies.json" if store.exists("status/dependencies.json") else "published on the next change"))
    except Exception as e:  # noqa: BLE001
        out.append(_c("Service", "S3 mailbox reachable", "fail", type(e).__name__))
    from genie_ai.intake.poller import poller

    out.append(_c("Service", "Intake poller running", "ok" if poller.status.get("running") else ("warn" if s.env == "dev" else "fail"),
                  f"last poll {poller.status.get('last_poll') or 'never'}" + (f" · {poller.status['last_error']}" if poller.status.get("last_error") else "")))
    with session_scope() as db:
        last_guard = db.scalar(select(func.max(Run.received_at)).where(Run.origin == "guard"))
        stuck = db.scalar(select(func.count()).select_from(IntakeObject).where(IntakeObject.status == "failed"))
        replays = list(db.scalars(select(Incident).join(Run, Run.run_id == Incident.run_id)
                                  .where(Run.origin == "replay", Incident.review_verdict != "")))
        verified = db.scalar(select(func.count()).select_from(VerifiedAnswer).where(VerifiedAnswer.enabled.is_(True)))
    out.append(_c("Service", "Uploads that failed processing", "ok" if not stuck else "warn",
                  f"{stuck} – see Intake & AI cost" if stuck else "none"))

    from genie_ai.kb.vector_index import active_index
    from genie_ai.triage.knowledge import get_knowledge

    k = get_knowledge(s)
    out.append(_c("Diagnosis", "Rules loaded", "ok" if len(k.rules) >= 5 else "warn", f"{len(k.rules)} rules, {verified} verified answers"))
    out.append(_c("Diagnosis", "Past-ticket index active", "ok" if active_index.version else "warn",
                  f"v{active_index.version}" if active_index.version else "build it on Embeddings & index"))
    out.append(_c("Diagnosis", "Embedding model is the AI platform's",
                  "ok" if s.embedding_provider != "local_hash" else ("warn" if s.env == "dev" else "fail"), s.embedding_provider))
    out.append(_c("Diagnosis", "AI diagnosis configured", "ok" if s.llm_provider != "none" else "warn",
                  f"{s.llm_model}, cap {s.llm_daily_token_cap:,} tokens/day" if s.llm_provider != "none" else "off – rules and past tickets only"))
    default_markers = ["Creating ICON record", "Saving to ICON", "Submitting"]
    out.append(_c("Diagnosis", "Write-step markers set for the pilot task", "warn" if s.write_step_markers == default_markers else "ok",
                  "still the placeholder values" if s.write_step_markers == default_markers else ", ".join(s.write_step_markers)))
    if replays:
        acc = sum(1 for i in replays if i.review_verdict == "correct") / len(replays)
        out.append(_c("Diagnosis", "Replay accuracy (W3 exit: ≥ 30 reviewed, ≥ 80% correct)",
                      "ok" if len(replays) >= 30 and acc >= 0.8 else "warn", f"{round(100 * acc)}% of {len(replays)} reviewed replays"))
    else:
        out.append(_c("Diagnosis", "Replay accuracy (W3 exit: ≥ 30 reviewed, ≥ 80% correct)", "warn",
                      "no reviewed replays yet – replay the pilot task's failed logs and review them"))

    out.append(_c("Desktop", "GenieGuard reports received", "ok" if last_guard else "warn",
                  f"last {last_guard:%Y-%m-%d %H:%M} UTC" if last_guard else "none yet – run the UAT test script"))

    out.append(_c("Jira", "Jira integration", "ok" if s.jira_enabled else "warn",
                  f"{s.jira_base_url} · {s.jira_project_key} · {s.jira_create_mode}" if s.jira_enabled else "off – L2 records keys by hand"))
    out.append(_c("Email", "Email provider", "ok" if s.notify_provider in ("graph", "ews") else "warn",
                  {"graph": f"Microsoft Graph from {s.graph_sender}", "ews": "Exchange (EWS) from the shared mailbox",
                   "log": "log only – nothing is sent", "none": "off"}[s.notify_provider]))
    out.append(_c("Email", "Prod Support mailbox", "ok" if s.prod_support_email else "fail", s.prod_support_email or "GENIE_PROD_SUPPORT_EMAIL not set"))
    if s.env == "uat":
        out.append(_c("Email", "UAT test users", "ok" if s.test_users or s.notify_provider not in ("graph", "ews") else "fail",
                      ", ".join(s.test_users) or "GENIE_UAT_TEST_USERS empty"))
    out.append(_c("Email", "User directory", "ok" if s.directory_provider != "none" else "warn",
                  s.directory_provider if s.directory_provider != "none" else "off – users get no email"))
    out.append(_c("Pilot", "Pilot users listed", "ok" if s.pilot_users else "warn",
                  f"{len(s.pilot_users)} users" if s.pilot_users else "GENIE_PILOT_USERS empty"))
    mode = pilot.get("pilot_mode")
    out.append(_c("Pilot", "Pilot mode", "ok", "SHADOW – users see today's process" if mode == "shadow" else "LIVE – users see answers"))

    if live:
        if s.jira_enabled:
            from genie_ai.connectors.jira import JiraClient

            try:
                c = JiraClient()
                me, proj = c.myself(), c.project()
                out.append(_c("Jira", "Jira connection", "ok", f"as {me.get('name') or me.get('displayName')} · {proj.get('name')}"))
            except IntegrationError as e:
                out.append(_c("Jira", "Jira connection", "fail", str(e)))
        if s.embedding_provider != "local_hash":
            from genie_ai.kb.service import check_embedding_connection

            r = check_embedding_connection()
            out.append(_c("Diagnosis", "AI platform connection", "ok" if r.get("ok") else "fail",
                          r.get("error") or f"{r.get('latency_ms', '?')} ms"))
        if s.notify_provider == "ews":
            from genie_ai.connectors import ews_mail

            try:
                ews_mail.check_signin()
                out.append(_c("Email", "Exchange (EWS) sign-in", "ok", "shared mailbox resolved"))
            except IntegrationError as e:
                out.append(_c("Email", "Exchange (EWS) sign-in", "fail", str(e)))
        if s.notify_provider == "graph":
            from genie_ai.connectors import graph

            try:
                graph.check_signin()
                out.append(_c("Email", "Microsoft Entra sign-in", "ok", "token issued"))
            except IntegrationError as e:
                out.append(_c("Email", "Microsoft Entra sign-in", "fail", str(e)))
        if s.directory_provider != "none" and s.pilot_users:
            from genie_ai.notify import directory

            missing = []
            for uid in s.pilot_users:
                try:
                    if not directory.lookup(uid, refresh=True):
                        missing.append(uid)
                except IntegrationError as e:
                    missing.append(f"{uid} ({e})")
            out.append(_c("Pilot", "Pilot users have an email address", "ok" if not missing else "warn",
                          "all found" if not missing else f"not found: {', '.join(missing[:10])}"))
    return out


@router.get("/pilot/readiness")
def get_readiness(live: bool = False) -> dict:
    checks = readiness(live)
    with session_scope() as db:
        signed = {x.key: x for x in db.scalars(select(Signoff))}
        signoffs = [{"key": k, "owner": o, "label": lbl, "signed": k in signed,
                     "signed_by": signed[k].signed_by if k in signed else "",
                     "signed_at": signed[k].signed_at if k in signed else None,
                     "note": signed[k].note if k in signed else ""} for k, o, lbl in SIGNOFFS]
    fails = sum(1 for c in checks if c["status"] == "fail")
    open_signoffs = sum(1 for x in signoffs if not x["signed"])
    return {"checks": checks, "signoffs": signoffs, "fails": fails, "warnings": sum(1 for c in checks if c["status"] == "warn"),
            "open_signoffs": open_signoffs, "ready_for_live": fails == 0 and open_signoffs == 0}


class SignIn(BaseModel):
    note: str = Field("", max_length=500)


@router.post("/pilot/signoffs/{key}")
def sign(key: str, body: SignIn, user: User = Depends(current_user)) -> dict:
    if key not in {k for k, _, _ in SIGNOFFS}:
        raise HTTPException(404, "Unknown sign-off")
    with session_scope() as db:
        db.merge(Signoff(key=key, signed_by=user.id, note=body.note, signed_at=utcnow()))
        audit(db, user.id, "signoff.signed", "signoff", key, note=body.note)
    return {"key": key, "signed": True}


@router.delete("/pilot/signoffs/{key}")
def unsign(key: str, user: User = Depends(current_user)) -> dict:
    with session_scope() as db:
        row = db.get(Signoff, key)
        if row:
            db.delete(row)
            audit(db, user.id, "signoff.withdrawn", "signoff", key)
    return {"key": key, "signed": False}


# ── daily report ──────────────────────────────────────────────────────────────────────
def daily_report_html(days: int = 1) -> tuple[str, str]:
    from genie_ai.api.routers.dashboard import dashboard
    from genie_ai.notify.templates import _link, page

    d = dashboard(days=days, include_replays=False)
    mode = pilot.get("pilot_mode").upper()
    status = {"met": "✓ met", "missed": "✕ below target", "no_data": "– no data"}
    facts = {m["label"]: f"{m['display']}  (target {m['target']}, {status[m['status']]}) – {m['detail']}" for m in d["measures"]}
    t = d["tickets"]
    facts.update({
        "Failures": str(d["total"]),
        "Kept out of the bot queue": str(t["kept_out"]),
        "Ticket requests": f"{t['requested']} ({t['raised'] + t['manual']} new in Jira, {t['linked']} added to open tickets, {t['waiting']} waiting)",
        "Fix worked on rerun": f"{d['fix']['success']} of {d['fix']['success'] + d['fix']['failed']}",
        "Outages": f"{d['outages']['opened']} detected, {d['outages']['open_now']} open now",
    })
    with session_scope() as db:
        to_review = db.scalar(select(func.count()).select_from(Incident).join(Run, Run.run_id == Incident.run_id)
                              .where(Run.origin != "replay", Incident.review_verdict == "", Incident.state != "CLOSED"))
    subject = f"Genie AI pilot – last {'24 hours' if days == 1 else f'{days} days'} ({mode} mode): {d['total']} failures"
    rep = d["recurring"][:5]
    paragraphs = [f"Pilot mode: {mode}. {to_review} incidents are waiting for review – please mark each one correct or wrong."]
    if rep:
        paragraphs.append("Repeat errors: " + "; ".join(f"{r['bot']} – {r['title']} ({r['count']}×, {r['users']} users)" for r in rep))
    html = page(subject, "info", paragraphs, facts=facts,
                raw_html=f"{_link('/dashboard', 'Open the dashboard')} {_link('/review', 'Review queue')}")
    return subject, html


@router.get("/pilot/report", response_class=HTMLResponse)
def report_preview(days: int = Query(1, ge=1, le=30)) -> str:
    return daily_report_html(days)[1]


@router.post("/pilot/report/send")
def report_send(days: int = Query(1, ge=1, le=30), user: User = Depends(current_user)) -> dict:
    from genie_ai.notify import outbox

    subject, html = daily_report_html(days)
    nid = outbox.enqueue("pilot_report", f"pilot_report:manual:{utcnow().isoformat()}", ["prod_support"], subject, html)
    return {"notification_id": nid}


def maybe_send_daily_report() -> bool:
    """Called by the integration worker; one report per day at pilot_report_hour_utc."""
    s = get_settings()
    now = utcnow()
    if s.pilot_report_hour_utc is None or now.hour != s.pilot_report_hour_utc:
        return False
    from genie_ai.notify import outbox

    subject, html = daily_report_html(1)
    return outbox.enqueue("pilot_report", f"pilot_report:{now.date().isoformat()}", ["prod_support"], subject, html) is not None


# ── export for the metrics pack ───────────────────────────────────────────────────────
@router.get("/reports/incidents.csv")
def incidents_csv(days: int = Query(30, ge=1, le=365), include_replays: bool = False) -> StreamingResponse:
    """No employee numbers or machine names: the metrics pack goes beyond Prod Support."""
    since = utcnow() - timedelta(days=days)
    cols = ["incident_id", "created_at_utc", "bot", "origin", "mode", "failure_type", "category", "reviewed_category",
            "review", "answer_source", "rule_id", "verified", "state", "rerun_mode", "ticket_recommended",
            "ticket_request", "jira_key", "fix_result", "tokens", "cost_usd", "exception_type", "title"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    with session_scope() as db:
        q = select(Incident, Run).join(Run, Run.run_id == Incident.run_id).where(Incident.created_at >= since)
        if not include_replays:
            q = q.where(Run.origin != "replay")
        tickets = {t.incident_id: t for t in db.scalars(select(TicketRequest))}
        for i, r in db.execute(q.order_by(Incident.id)).all():
            t = tickets.get(i.id)
            d = i.decision or {}
            w.writerow([i.id, i.created_at.isoformat(), i.bot, r.origin, r.mode, r.failure_type, i.category,
                        i.corrected_category or i.category if i.review_verdict else "", i.review_verdict, i.source,
                        i.rule_id, i.verified, i.state, (d.get("rerun") or {}).get("mode", ""),
                        bool((d.get("ticket") or {}).get("recommended")), t.status if t else "", t.jira_key if t else "",
                        (i.outcome or {}).get("result", ""), i.tokens_in + i.tokens_out, round(i.cost_usd, 6),
                        i.exception_type, d.get("title", "")])
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="genie-ai-incidents-{days}d.csv"'})
