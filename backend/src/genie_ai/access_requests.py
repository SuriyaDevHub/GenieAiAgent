"""Request access: a user without access to a bot, a task or a Genie-owned business drive asks for it from the
GenieGuard window. The request goes to the Genie team's Jira as its own small ticket (employee number, bot, task,
the access needed and the date – never logs, names or emails). One open request per user + bot + task; asking again
shows "Access already requested – KEY". Done in Jira → the user is told access was granted (or declined).
Access requests are never bot failures or known issues."""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select

from genie_ai.config import get_settings
from genie_ai.db import ControlSetting, Incident, JiraTicket, TicketRequest, audit, session_scope, utcnow

log = logging.getLogger(__name__)
KEY = "access_requests"
DEFAULTS = {"label": "GENIE-ACCESS", "team": "Genie team"}  # project, issue type and epic: the same as incident tickets
OPEN = ("pending", "raised", "linked", "failed")
DECLINED = ("won't do", "wont do", "declined", "rejected", "won't fix", "not approved", "cannot reproduce")


def settings() -> dict:
    s = get_settings()
    with session_scope() as db:
        row = db.get(ControlSetting, KEY)
        v = dict(row.value) if row else {}
    out = {**DEFAULTS, **{k: v[k] for k in DEFAULTS if v.get(k)}}
    # shown read-only: access requests go where incident tickets go
    out.update(project=s.jira_project_key, issue_type=s.jira_issue_type, epic=s.jira_epic_key or "")
    return out


def save_settings(values: dict, actor: str) -> dict:
    import re

    clean = {}
    for k in DEFAULTS:
        v = str(values.get(k, "") or "").strip()[:60]
        if k == "label" and v and not re.fullmatch(r"[A-Za-z0-9_\-]{2,50}", v):
            raise ValueError("Label: letters, digits, - and _ only (no spaces)")
        clean[k] = v
    with session_scope() as db:
        row = db.get(ControlSetting, KEY)
        if row is None:
            db.add(ControlSetting(key=KEY, value=clean, updated_by=actor))
        else:
            row.value, row.updated_by = clean, actor
        audit(db, actor, "access_requests.settings", "control", KEY, **clean)
    return settings()


def is_access(inc: Incident) -> bool:
    return bool((inc.decision or {}).get("access"))


def open_request(db, user_id: str, bot: str, task: str, exclude: int | None = None) -> TicketRequest | None:
    """The user's open access request for this bot + task (any run), if there is one."""
    if not user_id:
        return None
    q = (select(TicketRequest).join(Incident, Incident.id == TicketRequest.incident_id)
         .where(TicketRequest.kind == "access", TicketRequest.user_id == user_id, Incident.bot == bot,
                Incident.task == (task or ""), TicketRequest.status.in_(OPEN))
         .order_by(TicketRequest.id))
    for tr in db.scalars(q):
        if tr.id == exclude:
            continue
        if tr.jira_key:
            jt = db.get(JiraTicket, tr.jira_key)
            if jt is not None and jt.status_category == "done":
                continue
        return tr
    return None


def on_request(db, tr: TicketRequest, inc: Incident) -> str:
    """Called inside create_ticket_request for an access incident. Returns the existing key when already asked."""
    tr.kind = "access"
    prev = open_request(db, tr.user_id, inc.bot, inc.task or "", exclude=tr.id)
    if prev is None:
        return ""
    tr.status, tr.jira_key, tr.handled_by = "linked", prev.jira_key, "access-already-requested"
    tr.note = (f"Access already requested ({prev.jira_key})" if prev.jira_key
               else f"Access already requested (request #{prev.id}, Jira pending)")
    return prev.jira_key or f"request #{prev.id}"


def build_fields(inc: Incident, tr: TicketRequest) -> dict:
    s, cfg = get_settings(), settings()
    from genie_ai.integrations import jira_format as jf

    needed = ((inc.decision or {}).get("access") or {}).get("needed") or "this bot task"
    when = (tr.submitted_at or utcnow()).strftime("%d %b %Y %H:%M UTC")
    desc = "\n".join([
        "h3. Access request:", f"Please give employee *{tr.user_id or 'unknown'}* access to *{jf._one_line(needed, 200)}*.", "",
        "h3. Where it was refused:", f"Bot: {inc.bot or '–'}", f"Task: {inc.task or '–'}", f"Refused on: {when}",
        "The bot (or the Genie wrapper) refused to download or start this for the user. No logs are attached.", "",
        "h3. When done:", "Move this ticket to Done – the user is emailed that access was granted. "
        "If the access is not approved, close it as Won't Do / Declined – the user is told it was declined.",
        "", "----", f"Genie reference: R-{inc.run_id[:24]} · created by Genie Pulse (AI L1 Production Support)"])
    # the same project, issue type, epic and components as incident tickets – only the label differs
    fields = {"project": {"key": s.jira_project_key}, "issuetype": {"name": s.jira_issue_type},
              "summary": jf.summary(inc.bot, inc.task or "", f"Access request: {needed}"),
              "description": desc, "labels": [cfg["label"]]}
    for k, v in s.jira_extra_fields.items():
        fields.setdefault(k, v)
    if s.jira_components:
        fields["components"] = [{"name": c} for c in s.jira_components]
    if s.jira_epic_key:  # Server/DC: Epic Link custom field; Cloud: parent
        if s.jira_epic_link_field:
            fields[s.jira_epic_link_field] = s.jira_epic_key
        else:
            fields["parent"] = {"key": s.jira_epic_key}
    return fields


def after_created(db, key: str, inc: Incident) -> None:
    jt = db.get(JiraTicket, key)
    if jt is None:
        db.add(JiraTicket(key=key, bot=inc.bot, task=inc.task or "", signature="", kind="access",
                          summary=f"Access request: {((inc.decision or {}).get('access') or {}).get('needed', '')}"[:255],
                          status="Open"))


def team_email(tr_id: int, key: str) -> None:
    from genie_ai.notify import templates as em
    from genie_ai.notify.outbox import enqueue

    with session_scope() as db:
        tr = db.get(TicketRequest, tr_id)
        inc = db.get(Incident, tr.incident_id)
        needed = ((inc.decision or {}).get("access") or {}).get("needed", "")
        bot, task = inc.bot, inc.task or ""
    html = em.render(em.Email(audience="team", status="info", status_label="Access request",
                              title=f"Access requested – {bot} · {task}" if task else f"Access requested – {bot}",
                              intro=[f"A user asked for access to {needed or 'a bot task'}. The request is in Jira."],
                              facts={"Jira": key or "pending", "Bot": bot, "Task": task or "–"},
                              ref=f"Incident #{inc.id}" + (f" · {key}" if key else "")))
    enqueue("access_requested", f"access_requested:{tr_id}", ["prod_support"], f"Access requested – {bot} {task}".strip(),
            html, inc.id, ref=key)


def on_done(key: str, resolution: str) -> int:
    """The access ticket was closed: tell each user who asked whether access was granted or declined."""
    from genie_ai.notify import templates as em
    from genie_ai.notify.outbox import enqueue

    declined = (resolution or "").strip().lower() in DECLINED
    with session_scope() as db:
        rows = db.execute(select(TicketRequest, Incident).join(Incident, Incident.id == TicketRequest.incident_id)
                          .where(TicketRequest.jira_key == key, TicketRequest.kind == "access")).all()
        users = {}
        for tr, inc in rows:
            tr.status = "handled"
            inc.state = "CLOSED" if declined else "RESOLVED"
            users.setdefault(tr.user_id, (inc.bot, inc.task or "", ((inc.decision or {}).get("access") or {}).get("needed", "")))
        audit(db, "system", "access_request.closed", "jira_ticket", key, declined=declined, users=len(users))
    for uid, (bot, task, needed) in users.items():
        if not uid:
            continue
        what = needed or (f"{bot} – {task}" if task else bot)
        if declined:
            e = em.Email(audience="user", status="warn", status_label="Access declined",
                         title=f"Your access request was declined – {what}",
                         intro=["The Genie team looked at your request and could not give this access.",
                                "If you still need it, please ask your manager to approve it with the Genie team."],
                         facts={"Request": key, "Bot": bot, "Task": task or "–"}, ref=key)
        else:
            e = em.Email(audience="user", status="ok", status_label="Access granted",
                         title=f"Access granted – you can run {task or bot} now",
                         intro=[f"The Genie team gave you access to {what}."],
                         steps_title="Next", steps=["Open Genie Bot again (the access is loaded at start)",
                                                    f"Run {task or bot} as usual"],
                         facts={"Request": key, "Bot": bot, "Task": task or "–"}, ref=key)
        enqueue("access_closed", f"access_closed:{key}:{uid}", [f"user:{uid}"], e.title, em.render(e), ref=key)
    return len(users)


def listing(days: int = 60) -> list[dict]:
    """For L2: access requests of the last N days, newest first (employee numbers are L2/manager only)."""
    since = utcnow() - timedelta(days=days)
    with session_scope() as db:
        rows = db.execute(select(TicketRequest, Incident).join(Incident, Incident.id == TicketRequest.incident_id)
                          .where(TicketRequest.kind == "access", TicketRequest.submitted_at >= since)
                          .order_by(TicketRequest.id.desc())).all()
        out = []
        for tr, inc in rows:
            jt = db.get(JiraTicket, tr.jira_key) if tr.jira_key else None
            out.append({"id": tr.id, "incident_id": inc.id, "user_id": tr.user_id, "bot": inc.bot, "task": inc.task or "",
                        "needed": ((inc.decision or {}).get("access") or {}).get("needed", ""),
                        "status": tr.status, "jira_key": tr.jira_key, "jira_status": jt.status if jt else "",
                        "resolution": jt.resolution if jt else "", "note": tr.note, "error": tr.jira_error[:200],
                        "submitted_at": tr.submitted_at})
    return out
