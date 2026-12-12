"""What gets emailed, to whom, and when (TECHNICAL_WORKFLOW §10). Never raises: email must not break triage."""

from __future__ import annotations

import functools
import logging

from sqlalchemy import select

from genie_ai.config import get_settings
from genie_ai.db import DependencyIncident, Incident, KnownIssue, Run, TicketRequest, session_scope
from genie_ai.integrations.jira import CATEGORY_LABEL
from genie_ai.notify.outbox import enqueue
from genie_ai.notify.templates import _link, jira_link, page

log = logging.getLogger(__name__)
TONE = {"EXTERNAL_DEPENDENCY": "warn", "ENVIRONMENT": "ok", "ACCESS": "ok", "DATA": "ok", "BOT_DEFECT": "bad",
        "UNKNOWN": "info"}
RERUN_TEXT = {"auto": "The task was rerun automatically.", "on_recovery": "It will be rerun when the system is back.",
              "offer": "You can rerun the task now.", "after_user_fix": "Rerun the task after the steps above.",
              "none": "Please do not rerun it until support has looked at it."}


def _safe(fn):
    @functools.wraps(fn)
    def wrap(*a, **kw):
        try:
            return fn(*a, **kw)
        except Exception as e:  # noqa: BLE001
            log.warning("notification %s not queued: %s", fn.__name__, type(e).__name__)
            return None
    return wrap


def _users_for_key(key: str) -> list[tuple[str, str]]:
    """(user_id, bot) of everyone whose ticket request points at this Jira key."""
    with session_scope() as s:
        rows = s.execute(select(TicketRequest.user_id, Incident.bot).join(Incident, Incident.id == TicketRequest.incident_id)
                         .where(TicketRequest.jira_key == key)).all()
    return list(dict.fromkeys((u, b) for u, b in rows if u))


@_safe
def ticket_raised(tr_id: int, linked: bool = False) -> None:
    s = get_settings()
    with session_scope() as db:
        tr = db.get(TicketRequest, tr_id)
        inc = db.get(Incident, tr.incident_id)
        key, uid, urgency, auto = tr.jira_key, tr.user_id, tr.urgency, tr.source == "auto"
        bot, title, iid, category = inc.bot, (inc.decision or {}).get("title", ""), inc.id, inc.category
    if uid:
        if linked:
            subject = f"Known issue {key}: your {bot} failure was added to it"
            text = [f"The failure you reported (“{title}”) is already being handled by Genie L2 support "
                    f"as ticket {key}. Your report has been added to it, so there is no need to raise another one.",
                    "You will get an email when the ticket is resolved."]
        else:
            subject = f"Genie support ticket {key} raised for {bot}"
            text = [("Your unattended run failed and could not be fixed automatically, so a ticket was raised for you: "
                     if auto else "Thank you – your ticket has been raised with Genie L2 support: ") + f"{key}.",
                    s.ticket_sla_text, "You will get an email when an engineer picks it up and when it is resolved."]
        enqueue("ticket_raised", f"ticket_raised:{tr_id}", [f"user:{uid}"], subject,
                page(subject, "info", text, facts={"Bot": bot, "Problem": title, "Ticket": key},
                     raw_html=f"Ticket: {jira_link(key)}"), incident_id=iid, ref=key)
    if s.notify_l2_on_ticket and not linked:
        subject = f"New Genie ticket {key}: {bot} – {title}"
        enqueue("ticket_l2", f"ticket_l2:{key}", ["prod_support"], subject,
                page(subject, "bad" if urgency == "urgent" else "info",
                     ["A Genie bot failure needs Genie L2 support." + (" Marked URGENT by the user." if urgency == "urgent" else "")],
                     facts={"Bot": bot, "Diagnosis": CATEGORY_LABEL.get(category, category), "User": uid, "Requested by": "unattended run" if auto else "user"},
                     raw_html=f"{jira_link(key)} {_link(f'/incidents/{iid}', 'Open in the Genie AI console')}"),
                incident_id=iid, ref=key)


@_safe
def ticket_assigned(key: str) -> None:
    for uid, bot in _users_for_key(key):
        subject = f"Genie support is working on {key}"
        enqueue("ticket_assigned", f"ticket_assigned:{key}:{uid}", [f"user:{uid}"], subject,
                page(subject, "info", [f"An engineer from Genie L2 support has picked up ticket {key} for {bot}.",
                                       "You will get an email when it is resolved."], raw_html=jira_link(key)), ref=key)


@_safe
def ticket_resolved(key: str, resolution: str = "") -> None:
    for uid, bot in _users_for_key(key):
        subject = f"{key} resolved – please rerun {bot}"
        enqueue("ticket_resolved", f"ticket_resolved:{key}:{uid}", [f"user:{uid}"], subject,
                page(subject, "ok", [f"Genie L2 support has resolved ticket {key}" + (f" ({resolution})." if resolution else ".")],
                     steps=[f"Run {bot} again from your Bot task list.",
                            "If it fails again, GenieGuard reports it automatically – no need to email support."],
                     raw_html=jira_link(key)), ref=key)


@_safe
def unattended_result(inc_id: int) -> None:
    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        run = db.get(Run, inc.run_id)
        d = inc.decision or {}
        uid, bot, cat = (run.user_id if run else ""), inc.bot, inc.category
    rerun = (d.get("rerun") or {}).get("mode") or "none"
    subject = f"Unattended {bot} run failed: {d.get('title', 'error')}"
    body = page(subject, TONE.get(cat, "info"), [d.get("message", ""), RERUN_TEXT.get(rerun, "")],
                steps=d.get("user_steps") or None,
                facts={"Bot": bot, "Who should act": d.get("owner", ""), "Run": inc.run_id,
                       "Ticket": "raised automatically for Genie L2" if (d.get("ticket") or {}).get("auto_submit") else ""},
                raw_html=_link(f"/incidents/{inc_id}", "Details in the Genie AI console"))
    enqueue("unattended_result", f"unattended:{inc_id}", [f"user:{uid}"] if uid else [], subject, body, inc_id)
    enqueue("unattended_l2", f"unattended_l2:{inc_id}", ["prod_support"], subject, body, inc_id)


def _dep(di_id: int):
    from genie_ai.triage.knowledge import get_knowledge

    with session_scope() as db:
        di = db.get(DependencyIncident, di_id)
        db.expunge(di)
    return di, get_knowledge(get_settings()).dependencies.get(di.dependency_id)


@_safe
def outage_opened(di_id: int) -> None:
    di, dep = _dep(di_id)
    name = dep.name if dep else di.dependency_id
    subject = f"Outage: {name} appears to be down (Genie bots affected)"
    enqueue("outage_opened", f"outage_opened:{di_id}", ["prod_support", f"owner:{di.dependency_id}"], subject,
            page(subject, "warn", [f"Genie bot runs are failing because {name} seems unavailable.",
                                   "Users are told to wait and no bot tickets are raised for these failures. "
                                   "Safe runs will be rerun when the outage is marked as recovered in the console."],
                 facts={"Detected by": di.source, "Owner team": dep.owner_team if dep else "", "Outage id": str(di_id)},
                 raw_html=_link("/outages", "Systems & outages")), ref=f"outage:{di_id}")


@_safe
def outage_recovered(di_id: int) -> None:
    di, dep = _dep(di_id)
    name = dep.name if dep else di.dependency_id
    with session_scope() as db:
        rows = db.execute(select(Run.user_id, Run.bot).join(Incident, Incident.run_id == Run.run_id)
                          .where(Incident.dependency_incident_id == di_id, Run.origin != "replay")).all()
    for uid, bot in dict.fromkeys((u, b) for u, b in rows if u):
        subject = f"{name} is back – you can run {bot} again"
        enqueue("outage_recovered", f"outage_recovered:{di_id}:{uid}:{bot}", [f"user:{uid}"], subject,
                page(subject, "ok", [f"{name} is working again. Your earlier {bot} run failed because of it."],
                     steps=[f"Run {bot} again from your Bot task list (if it was not rerun automatically)."]),
                ref=f"outage:{di_id}")
    subject = f"Recovered: {name}"
    enqueue("outage_recovered_l2", f"outage_recovered_l2:{di_id}", ["prod_support", f"owner:{di.dependency_id}"],
            subject, page(subject, "ok", [f"{name} was marked as recovered. {di.affected_runs} bot runs were affected; "
                                          "their users have been told."]), ref=f"outage:{di_id}")



# ── known issues ──────────────────────────────────────────────────────────────────────
@_safe
def known_issue_matched(inc_id: int, ki_id: int) -> None:
    """Once per user per known issue: your failure is a known issue, L2 has ticket X, no need to raise another."""
    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        run = db.get(Run, inc.run_id) if inc else None
        ki = db.get(KnownIssue, ki_id)
        if not (inc and run and run.user_id and ki and ki.jira_key and ki.status == "confirmed"):
            return
        uid, bot, task, key, title, workaround = run.user_id, inc.bot, inc.task or "", ki.jira_key, ki.title, ki.workaround
        advice = (inc.decision or {}).get("user_steps") or []
    subject = f"Known issue {key}: {bot}{' – ' + task if task else ''} – {title}"
    steps = ([workaround] if workaround else []) + [x for x in advice if x != workaround][:3]
    enqueue("known_issue_user", f"known_issue:{ki_id}:user:{uid}", [f"user:{uid}"], subject,
            page(subject, "info", [f"The failure of your {bot} run is a known issue. Genie L2 support is already working "
                                   f"on it as ticket {key} – you do not need to raise a ticket or email support.",
                                   "You will get an email when it is fixed."],
                 steps=steps or None, facts={"Bot": bot, "Task": task, "Problem": title, "Ticket": key},
                 raw_html=f"Ticket: {jira_link(key)}"), incident_id=inc_id, ref=key)


def _known_issue_users(ki_id: int) -> tuple[KnownIssue | None, list[str]]:
    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None:
            return None, []
        users = list(dict.fromkeys(u for u in db.scalars(select(Run.user_id).join(Incident, Incident.run_id == Run.run_id)
                                                          .where(Incident.known_issue_id == ki_id)) if u))
        db.expunge(ki)
    return ki, users


@_safe
def known_issue_resolved(ki_id: int, resolution: str = "") -> None:
    ki, users = _known_issue_users(ki_id)
    if ki is None:
        return
    already = {u for u, _ in _users_for_key(ki.jira_key)} if ki.jira_key else set()  # they get ticket_resolved
    ref = ki.jira_key or f"known issue {ki.id}"
    for uid in users:
        if uid in already:
            continue
        subject = f"Fixed: {ki.bot} – {ki.title}"
        enqueue("known_issue_resolved", f"known_issue_resolved:{ki_id}:{(ki.resolved_at or ki.last_seen):%Y%m%d%H%M}:{uid}", [f"user:{uid}"],
                subject, page(subject, "ok", [f"Genie L2 support has fixed the known issue {ref}"
                                              + (f" ({resolution})." if resolution else ".")],
                              steps=[f"Run {ki.bot} again from your Bot task list.",
                                     "If it fails again, GenieGuard reports it automatically."],
                              raw_html=jira_link(ki.jira_key) if ki.jira_key else ""), ref=ref)


@_safe
def known_issue_regression(ki_id: int) -> None:
    ki, users = _known_issue_users(ki_id)
    if ki is None:
        return
    subject = f"Regression: known issue {ki.jira_key or ki.id} is back – {ki.bot}: {ki.title}"
    enqueue("known_issue_regression", f"known_issue_regression:{ki_id}:{(ki.resolved_at or ki.last_seen):%Y%m%d%H%M}", ["prod_support"],
            subject, page(subject, "bad", ["A known issue that was marked fixed has failed again. It is reopened in the "
                                           "Genie AI console; users are told it is known."],
                          facts={"Bot": ki.bot, "Ticket": ki.jira_key, "Users affected so far": str(len(users))},
                          raw_html=_link(f"/incidents/known/{ki_id}", "Open in the Genie AI console")), ref=ki.jira_key)
