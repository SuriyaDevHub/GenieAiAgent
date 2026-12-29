"""Jira, email (Microsoft 365) and user-directory integrations: status, tests, outbox."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from genie_ai import secrets
from genie_ai.api.deps import User, current_user
from genie_ai.config import get_settings
from genie_ai.connectors.jira import JiraClient
from genie_ai.contracts import IntegrationError
from genie_ai.db import Incident, JiraTicket, Notification, Run, TicketRequest, audit, session_scope, utcnow
from genie_ai.integrations import jira
from genie_ai.integrations.worker import worker
from genie_ai.notify import directory, outbox
from genie_ai.notify.templates import page

router = APIRouter(tags=["integrations"])


def _shown(s, field: str) -> str:
    """Values kept in the password repository are not shown in the console."""
    if not getattr(s, field):
        return "(not set)"
    return "(from Genie Auth passkey)" if secrets.from_passkey(field) else getattr(s, field)


@router.get("/integrations/status")
def status() -> dict:
    s = get_settings()
    with session_scope() as db:
        by_status = dict(db.execute(select(Notification.status, func.count()).group_by(Notification.status)).all())
        tickets = dict(db.execute(select(JiraTicket.status_category, func.count())
                                  .group_by(JiraTicket.status_category)).all())
        failed_requests = db.scalar(select(func.count()).select_from(TicketRequest)
                                    .where(TicketRequest.status == "failed"))
    return {
        "env": s.env,
        "jira": {"enabled": s.jira_enabled, "base_url": s.jira_base_url, "project": s.jira_project_key,
                 "auth": s.jira_auth, "epic": s.jira_epic_key, "epic_link_field": s.jira_epic_link_field or "parent",
                 "username": _shown(s, "jira_username") if s.jira_auth == "basic" else "",
                 "credentials_set": bool(s.jira_pat if s.jira_auth == "pat" else s.jira_password),
                 "create_mode": s.jira_create_mode, "link_duplicates": s.jira_link_duplicates,
                 "add_watcher": s.jira_add_watcher,
                 "sync_interval_s": s.jira_sync_interval_s, "tickets": tickets, "failed_requests": failed_requests},
        "email": {"provider": s.notify_provider,
                  "sender": _shown(s, "ews_mailbox") if s.notify_provider == "ews" else "",
                  "configured": bool(s.ews_mailbox and s.ews_username and s.ews_password)
                  if s.notify_provider == "ews" else False,
                  "endpoint": (_shown(s, "ews_endpoint") if s.ews_endpoint else "autodiscover")
                  if s.notify_provider == "ews" else "",
                  "cc": s.prod_support_cc,
                  "env": s.env, "test_users": s.test_users if s.env == "uat" else [],
                  "prod_support_email": _shown(s, "prod_support_email") if s.prod_support_email else "", "outbox": by_status},
        "directory": {"provider": s.directory_provider, "cache_hours": s.directory_cache_hours},
        "worker": worker.status,
        "secrets": secrets.status(),
        "storage": {"backend": s.storage_backend, "bucket": _shown(s, "s3_bucket"), "prefix": s.s3_prefix,
                    "log_bucket": _shown(s, "s3_log_bucket") if s.s3_log_bucket else _shown(s, "s3_bucket"), "log_prefix": s.intake_log_prefix,
                    "log_key_pattern": s.log_key_pattern, "explicit_keys": bool(s.s3_access_key_id)},
    }


@router.post("/integrations/secrets/refresh")
def refresh_secrets(user: User = Depends(current_user)) -> dict:
    """Fetch every Genie Auth passkey again now (e.g. after a password change)."""
    from genie_ai.connectors.genie_auth import clear_genie_auth_cache

    clear_genie_auth_cache()
    secrets.apply(get_settings(), force=True)
    with session_scope() as db:
        audit(db, user.id, "secrets.refreshed", "settings", "genie_auth")
    return secrets.status()


@router.post("/integrations/run")
def run_now(user: User = Depends(current_user)) -> dict:
    try:
        return worker.run_once(force_sync=True)
    except IntegrationError as e:
        raise HTTPException(502, str(e)) from None


@router.post("/integrations/jira/test")
def jira_test(user: User = Depends(current_user)) -> dict:
    try:
        c = JiraClient()
        me, proj = c.myself(), c.project()
        epic = None
        s = get_settings()
        if s.jira_epic_key:
            found = c.search(f'key = "{s.jira_epic_key}"', fields="issuetype,summary,status", limit=1)
            if not found:
                return {"ok": False, "error": f"Epic {s.jira_epic_key} not found (or no permission to see it)"}
            f = found[0].get("fields", {})
            epic = {"key": s.jira_epic_key, "summary": f.get("summary", ""),
                    "type": (f.get("issuetype") or {}).get("name", ""), "status": (f.get("status") or {}).get("name", ""),
                    "link_field": s.jira_epic_link_field or "parent"}
        try:
            fields_check = jira.check_create_fields(c)
        except IntegrationError as e:
            fields_check = ({"checked": False, "problems": [], "note": "this Jira does not offer createmeta"}
                            if "HTTP 404" in str(e) else {"checked": True, "problems": [str(e)]})
    except IntegrationError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "fields_check": fields_check, "account": me.get("name") or me.get("displayName", ""), "project": proj.get("name", ""),
            "issue_types": [t.get("name") for t in proj.get("issueTypes", [])][:20], "epic": epic}


class EmailTestIn(BaseModel):
    to: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)


@router.post("/integrations/email/test")
def email_test(body: EmailTestIn, user: User = Depends(current_user)) -> dict:
    """Sends a fixed test text to the typed address (any environment) through the same mail connector."""
    s = get_settings()
    if s.notify_provider == "none":
        return {"status": "off", "error": "notify_provider is none"}
    nid = outbox.enqueue("test", f"test:{utcnow().isoformat()}:{body.to}", [body.to], "Genie AI Support Service – test email",
                         page("Test email", "info", ["If you can read this, email from the Genie AI Support Service works."]))
    with session_scope() as db:
        n = db.get(Notification, nid)
        outbox.send_one(n)
        audit(db, user.id, "notification.test", "notification", nid, status=n.status)
        return {"id": nid, "status": n.status, "recipients": n.recipients, "error": n.error}


@router.get("/integrations/email/templates")
def email_templates(user: User = Depends(current_user)) -> list[dict]:
    """Every email the service sends, rendered with made-up data (what users and the Genie team will see)."""
    from genie_ai.notify import emails

    return emails.samples()


class EmailSampleIn(EmailTestIn):
    kind: str = Field(..., min_length=1, max_length=60)


@router.post("/integrations/email/templates/send")
def email_template_send(body: EmailSampleIn, user: User = Depends(current_user)) -> dict:
    """Send one sample (made-up data) to the typed address, to check it in real Outlook."""
    from genie_ai.notify import emails

    s = get_settings()
    if s.notify_provider == "none":
        return {"status": "off", "error": "notify_provider is none"}
    sample = next((x for x in emails.samples() if x["kind"] == body.kind), None)
    if sample is None:
        raise HTTPException(404, "unknown email type")
    nid = outbox.enqueue("test", f"sample:{utcnow().isoformat()}:{body.kind}:{body.to}", [body.to],
                         "[Sample] " + sample["subject"], sample["html"])
    with session_scope() as db:
        n = db.get(Notification, nid)
        outbox.send_one(n)
        audit(db, user.id, "notification.sample", "notification", nid, kind=body.kind, status=n.status)
        return {"id": nid, "status": n.status, "recipients": n.recipients, "error": n.error}


class DirectoryTestIn(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)


@router.post("/integrations/directory/test")
def directory_test(body: DirectoryTestIn, user: User = Depends(current_user)) -> dict:
    try:
        found = directory.lookup(body.user_id, refresh=True)
    except IntegrationError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "found": bool(found), "email": found[0] if found else "", "name": found[1] if found else ""}


# ── outbox ────────────────────────────────────────────────────────────────────────────
def _n(n: Notification, body: bool = False) -> dict:
    out = {"id": n.id, "kind": n.kind, "incident_id": n.incident_id, "ref": n.ref, "targets": n.targets,
           "recipients": n.recipients, "redirected": n.redirected, "subject": n.subject, "status": n.status,
           "attempts": n.attempts, "error": n.error, "created_at": n.created_at, "sent_at": n.sent_at}
    if body:
        out["body_html"] = n.body_html
    return out


@router.get("/notifications")
def list_notifications(status: str | None = None, kind: str | None = None, incident_id: int | None = None,
                       offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)) -> dict:
    with session_scope() as db:
        q = select(Notification)
        if status:
            q = q.where(Notification.status == status)
        if kind:
            q = q.where(Notification.kind == kind)
        if incident_id is not None:
            q = q.where(Notification.incident_id == incident_id)
        total = db.scalar(select(func.count()).select_from(q.subquery()))
        items = [_n(n) for n in db.scalars(q.order_by(Notification.id.desc()).offset(offset).limit(limit))]
    return {"total": total, "items": items}


@router.get("/notifications/{nid}")
def get_notification(nid: int) -> dict:
    with session_scope() as db:
        n = db.get(Notification, nid)
        if n is None:
            raise HTTPException(404, "Not found")
        return _n(n, body=True)


@router.post("/notifications/{nid}/resend")
def resend(nid: int, user: User = Depends(current_user)) -> dict:
    with session_scope() as db:
        n = db.get(Notification, nid)
        if n is None:
            raise HTTPException(404, "Not found")
        n.status, n.attempts, n.error = "queued", 0, ""
        audit(db, user.id, "notification.resend", "notification", nid)
    return {"id": nid, "status": "queued"}


# ── Jira ──────────────────────────────────────────────────────────────────────────────
@router.get("/incidents/{incident_id}/ticket-preview")
def ticket_preview(incident_id: int) -> dict:
    """The L2 Jira ticket exactly as the service would build it – identifiers kept masked in this preview."""
    s = get_settings()
    with session_scope() as db:
        inc = db.get(Incident, incident_id)
        if inc is None:
            raise HTTPException(404, "Incident not found")
        run = db.get(Run, inc.run_id)
        tr = db.scalar(select(TicketRequest).where(TicketRequest.incident_id == incident_id))
        draft = tr is None
        if draft:  # not requested yet: preview as if the user clicked "Raise ticket" without comments
            tr = TicketRequest(incident_id=incident_id, run_id=inc.run_id, source="user", urgency="normal",
                               user_id=run.user_id if run else "", comments_raw="", comments_masked="")
        fields = jira.build_fields(inc, run, tr, preview=True)
        duplicate = jira._open_duplicate(inc.bot or "unknown bot", inc.signature or "", inc.task or "")
        recommended = bool(((inc.decision or {}).get("ticket") or {}).get("recommended"))
    return {
        "draft": draft, "recommended": recommended, "duplicate_of": duplicate,
        "project": s.jira_project_key, "issue_type": s.jira_issue_type, "jira_enabled": s.jira_enabled,
        "summary": fields["summary"], "description": fields["description"], "labels": fields["labels"],
        "priority": (fields.get("priority") or {}).get("name", ""),
        "components": [c["name"] for c in fields.get("components", [])],
        "epic": s.jira_epic_key,
        "unmask_types": s.jira_unmask_types,
    }


@router.post("/ticket-requests/{tr_id}/jira")
def create_in_jira(tr_id: int, user: User = Depends(current_user)) -> dict:
    """Approve mode, or retry after a failure."""
    with session_scope() as db:
        tr = db.get(TicketRequest, tr_id)
        if tr is None:
            raise HTTPException(404, "Ticket request not found")
        if tr.status in ("failed", "not_needed"):  # not_needed: the rerun passed, but L2 wants a ticket anyway
            tr.status = "pending"
    try:
        return jira.process_request(tr_id, actor=user.id)
    except IntegrationError as e:
        raise HTTPException(502, str(e)) from None


@router.get("/jira/tickets")
def jira_tickets(open_only: bool = False, limit: int = Query(100, ge=1, le=500)) -> dict:
    with session_scope() as db:
        q = select(JiraTicket)
        if open_only:
            q = q.where(JiraTicket.status_category != "done")
        rows = db.scalars(q.order_by(JiraTicket.created_at.desc()).limit(limit))
        return {"items": [{"key": t.key, "bot": t.bot, "summary": t.summary, "status": t.status,
                           "status_category": t.status_category, "resolution": t.resolution, "assignee": t.assignee,
                           "occurrences": t.occurrences, "created_by_service": t.created_by_service,
                           "created_at": t.created_at, "synced_at": t.synced_at} for t in rows]}


# ── access requests (Genie team) ────────────────────────────────────────────────────────
@router.get("/access-requests")
def access_list(days: int = Query(60, ge=1, le=365)) -> dict:
    from genie_ai import access_requests

    return {"items": access_requests.listing(days), "settings": access_requests.settings()}


class AccessSettingsIn(BaseModel):
    project: str = Field("", max_length=20)
    issue_type: str = Field("", max_length=60)
    label: str = Field("", max_length=50)
    team: str = Field("", max_length=60)


@router.put("/access-requests/settings")
def access_settings(body: AccessSettingsIn, user: User = Depends(current_user)) -> dict:
    from genie_ai import access_requests

    try:
        return access_requests.save_settings(body.model_dump(), user.id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
