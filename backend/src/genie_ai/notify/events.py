"""What gets emailed, to whom, and when (TECHNICAL_WORKFLOW §10). Never raises: email must not break triage."""

from __future__ import annotations

import functools
import logging

from sqlalchemy import or_, select

from genie_ai import plain_language
from genie_ai.config import get_settings
from genie_ai.db import DependencyIncident, Incident, KnownIssue, Run, TicketRequest, session_scope, utcnow
from genie_ai.integrations.jira import CATEGORY_LABEL
from genie_ai.notify import emails as em
from genie_ai.notify.outbox import enqueue
from genie_ai.timezones import team_day

log = logging.getLogger(__name__)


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
                         .join(Run, Run.run_id == Incident.run_id)
                         .where(TicketRequest.jira_key == key,  # on the ticket: asked, or an overnight run
                                or_(TicketRequest.source == "user", Run.mode == "unattended"))).all()
    return list(dict.fromkeys((u, b) for u, b in rows if u))


@_safe
def ticket_raised(tr_id: int, linked: bool = False) -> None:
    s = get_settings()
    with session_scope() as db:
        tr = db.get(TicketRequest, tr_id)
        inc = db.get(Incident, tr.incident_id)
        key, uid, urgency, auto = tr.jira_key, tr.user_id, tr.urgency, tr.source == "auto"
        bot, task, title, iid, category = inc.bot, inc.task or "", (inc.decision or {}).get("title", ""), inc.id, inc.category
        first = inc.created_at
    if uid:
        if linked:
            subject, html = em.added_to_known_issue_user(key=key, bot=bot, task=task, title=title, ref=f"Incident #{iid}")
        else:
            subject, html = em.ticket_raised_user(key=key, bot=bot, task=task, title=title, auto=auto,
                                                  sla=s.ticket_sla_text, ref=f"Incident #{iid}")
        enqueue("ticket_raised", f"ticket_raised:{tr_id}", [f"user:{uid}"], subject, html, incident_id=iid, ref=key)
    if s.notify_l2_on_ticket and not linked:
        subject, html = em.new_ticket_team(key=key, bot=bot, tasks=[task] if task else [], title=title,
                                           diagnosis=CATEGORY_LABEL.get(category, category), runs=1, users=1,
                                           first_seen=team_day(first),
                                           console_path=f"/incidents/{iid}", urgent=urgency == "urgent",
                                           requested_by="unattended run" if auto else "user")
        enqueue("ticket_l2", f"ticket_l2:{key}", ["prod_support"], subject, html, incident_id=iid, ref=key)


ADD_ME_WAIT_MIN = 10  # Add me clicks on one ticket within this window go out as one team e-mail


def add_me_digest(now=None) -> int:
    """Team e-mail when users click Add me: one per ticket per window, each user once per ticket."""
    from datetime import timedelta

    from genie_ai.db import utcnow
    from genie_ai.integrations import jira_format as jf
    from genie_ai.integrations.jira import members_for

    now = now or utcnow()
    with session_scope() as db:
        rows = db.execute(select(TicketRequest, Incident).join(Incident, Incident.id == TicketRequest.incident_id)
                          .where(TicketRequest.source == "user", TicketRequest.status == "linked",
                                 TicketRequest.jira_key != "", TicketRequest.team_told_at.is_(None))).all()
        by_key: dict[str, list] = {}
        for tr, inc in rows:
            by_key.setdefault(tr.jira_key, []).append((tr, inc))
        due = {}
        for key, items in by_key.items():
            first = min(_aware(tr.updated_at or tr.submitted_at) for tr, _ in items)
            if now - first < timedelta(minutes=ADD_ME_WAIT_MIN):
                continue
            told = set(db.scalars(select(TicketRequest.user_id).where(TicketRequest.jira_key == key,
                                                                       TicketRequest.team_told_at.is_not(None))))
            fresh, seen = [], set(told)
            for tr, inc in items:
                tr.team_told_at = now
                if tr.user_id and tr.user_id not in seen:
                    seen.add(tr.user_id)
                    fresh.append((inc.id, inc.task or "", inc.bot, inc.known_issue_id))
            if fresh:
                due[key] = fresh
    sent = 0
    for key, fresh in due.items():
        ki_id = fresh[0][3]
        members = members_for(ki_id=ki_id) if ki_id else members_for(jira_key=key)
        on, others = jf.listed(members)
        subject, html = em.users_added_team(
            key=key, bot=fresh[0][2], added=[(i, t) for i, t, _, _ in fresh],
            listed=len({m.user_id for m in on if m.user_id}), counted=len({m.user_id for m in others if m.user_id}),
            runs=len(members), console_path=f"/incidents/known/{ki_id}" if ki_id else f"/incidents/{fresh[0][0]}")
        if enqueue("ticket_users_added", f"ticket_add:{key}:{min(i for i, _, _, _ in fresh)}", ["prod_support"],
                   subject, html, ref=key):
            sent += 1
    return sent


def _aware(t):
    from datetime import UTC

    return t.replace(tzinfo=UTC) if t is not None and t.tzinfo is None else t


@_safe
def ticket_assigned(key: str) -> None:
    for uid, bot in _users_for_key(key):
        subject, html = em.ticket_assigned_user(key=key, bot=bot, ref=key)
        enqueue("ticket_assigned", f"ticket_assigned:{key}:{uid}", [f"user:{uid}"], subject, html, ref=key)


@_safe
def ticket_resolved(key: str, resolution: str = "") -> None:
    users = _users_for_key(key)
    with session_scope() as db:
        done = {u for u, o in db.execute(select(TicketRequest.user_id, Incident.outcome)
                                         .join(Incident, Incident.id == TicketRequest.incident_id)
                                         .where(TicketRequest.jira_key == key)).all()
                if (o or {}).get("result") in ("success", "clean_run")}
    for uid, bot in users:
        if uid in done:  # already reran OK after the L1 resolution – no second "please rerun"
            continue
        subject, html = em.fixed_please_rerun_user(key=key, bot=bot, tasks=[], fix_text="", resolution=resolution,
                                                   ref=key)
        enqueue("ticket_resolved", f"ticket_resolved:{key}:{uid}", [f"user:{uid}"], subject, html, ref=key)
    with session_scope() as db:
        iid = db.scalar(select(TicketRequest.incident_id).where(TicketRequest.jira_key == key).limit(1))
    subject, html = em.ticket_fixed_team(key=key, bot=users[0][1] if users else "", title="", resolution=resolution,
                                         fix_text="", users=len({u for u, _ in users}),
                                         console_path=f"/incidents/{iid}" if iid else "/incidents")
    enqueue("ticket_resolved_l2", f"ticket_resolved_l2:{key}", ["prod_support"], subject, html, ref=key)


@_safe
def unattended_result(inc_id: int) -> None:
    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        run = db.get(Run, inc.run_id)
        d = inc.decision or {}
        uid, bot, task, cat = (run.user_id if run else ""), inc.bot, inc.task or "", inc.category
        write_step = bool(run and run.write_step_reached)
    title = d.get("title", "error")
    ticket_auto = bool((d.get("ticket") or {}).get("auto_submit"))
    ref = f"Incident #{inc_id}"
    if uid:
        subject, html = em.unattended_result_user(bot=bot, task=task, title=title, message=d.get("message", ""),
                                                  steps=list(d.get("user_steps") or []),
                                                  rerun=(d.get("rerun") or {}).get("mode") or "none",
                                                  write_step=write_step, ticket_auto=ticket_auto, ref=ref,
                                                  who=plain_language.owner_text(cat))
        enqueue("unattended_result", f"unattended:{inc_id}", [f"user:{uid}"], subject, html, inc_id)
    subject, html = em.unattended_result_team(bot=bot, task=task, title=title, diagnosis=CATEGORY_LABEL.get(cat, cat),
                                              owner=d.get("owner", ""), ticket_auto=ticket_auto,
                                              console_path=f"/incidents/{inc_id}", ref=ref)
    enqueue("unattended_l2", f"unattended_l2:{inc_id}", ["prod_support"], subject, html, inc_id)


def _dep(di_id: int):
    from genie_ai.triage.knowledge import get_knowledge

    with session_scope() as db:
        di = db.get(DependencyIncident, di_id)
        db.expunge(di)
    return di, get_knowledge(get_settings()).dependencies.get(di.dependency_id)


@_safe
def outage_opened(di_id: int) -> None:
    di, dep = _dep(di_id)
    subject, html = em.outage_opened_team(system=dep.name if dep else di.dependency_id, detected_by=di.source,
                                          owner_team=dep.owner_team if dep else "", runs=di.affected_runs or 0,
                                          ref=f"Outage #{di_id}")
    enqueue("outage_opened", f"outage_opened:{di_id}", ["prod_support", f"owner:{di.dependency_id}"], subject, html,
            ref=f"outage:{di_id}")


@_safe
def outage_updated(di_id: int) -> None:
    """L2 changed the ETA or the message of an open outage: one email per affected user per change (not the team)."""
    import hashlib

    from genie_ai.triage.engine import outage_message

    di, dep = _dep(di_id)
    if di.state not in ("OPEN", "SUSPECTED"):
        return
    name = dep.name if dep else di.dependency_id
    message = outage_message(dep, di) if dep else (di.user_message or "")
    version = hashlib.sha1(f"{di.eta}|{di.user_message}".encode()).hexdigest()[:10]
    with session_scope() as db:
        rows = db.execute(select(Run.user_id, Run.bot).join(Incident, Incident.run_id == Run.run_id)
                          .where(Incident.dependency_incident_id == di_id, Run.origin != "replay",
                                 Incident.state.notin_(["RESOLVED", "CLOSED"]))).all()
    for uid, bot in dict.fromkeys((u, b) for u, b in rows if u):
        subject, html = em.outage_updated_user(system=name, bot=bot, message=message, eta=di.eta or "",
                                               ref=f"Outage #{di_id}")
        enqueue("outage_updated", f"outage_updated:{di_id}:{version}:{uid}:{bot}", [f"user:{uid}"], subject, html,
                ref=f"outage:{di_id}")


@_safe
def outage_recovered(di_id: int) -> None:
    di, dep = _dep(di_id)
    name = dep.name if dep else di.dependency_id
    with session_scope() as db:
        rows = db.execute(select(Run.user_id, Run.bot).join(Incident, Incident.run_id == Run.run_id)
                          .where(Incident.dependency_incident_id == di_id, Run.origin != "replay")).all()
    for uid, bot in dict.fromkeys((u, b) for u, b in rows if u):
        subject, html = em.outage_recovered_user(system=name, bot=bot, ref=f"Outage #{di_id}")
        enqueue("outage_recovered", f"outage_recovered:{di_id}:{uid}:{bot}", [f"user:{uid}"], subject, html,
                ref=f"outage:{di_id}")
    subject, html = em.outage_recovered_team(system=name, runs=di.affected_runs or 0, ref=f"Outage #{di_id}")
    enqueue("outage_recovered_l2", f"outage_recovered_l2:{di_id}", ["prod_support", f"owner:{di.dependency_id}"],
            subject, html, ref=f"outage:{di_id}")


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
        advice = list((inc.decision or {}).get("user_steps") or [])
    subject, html = em.known_issue_user(key=key, bot=bot, task=task, title=title, workaround=workaround or "",
                                        advice=advice, ref=f"Incident #{inc_id}")
    enqueue("known_issue_user", f"known_issue:{ki_id}:{key}:user:{uid}", [f"user:{uid}"], subject, html,
            incident_id=inc_id, ref=key)


def _task_split(rows) -> list[str]:
    """'DMDS Bond Set-up (4 users, 9 runs)' per task, busiest first – counts only."""
    per: dict[str, list] = {}
    for r in rows:
        per.setdefault(r[1] or "–", []).append(r)
    out = sorted(per.items(), key=lambda kv: -len(kv[1]))
    return [f"{t} ({len({x[3] for x in rs if x[3]})} user(s), {len(rs)} run(s))" for t, rs in out]


@_safe
def known_issue_ticket_raised(ki_id: int, key: str, regression_of: str = "", record: dict | None = None) -> None:
    """Prod Support: a Jira ticket was raised for a known issue (one ticket for many failures)."""
    if not get_settings().notify_l2_on_ticket:
        return
    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None:
            return
        rows = db.execute(select(Incident.bot, Incident.task, Incident.category, Run.user_id, Incident.created_at,
                                 Incident.id)
                          .join(Run, Run.run_id == Incident.run_id, isouter=True)
                          .where(Incident.known_issue_id == ki_id)).all()
        title = ki.title
    category = next((r[2] for r in rows if r[2]), "")
    first = min((r[4] for r in rows if r[4]), default=None)
    subject, html = em.new_ticket_team(key=key, bot=", ".join(sorted({r[0] for r in rows if r[0]})),
                                       tasks=_task_split(rows), title=title,
                                       diagnosis=CATEGORY_LABEL.get(category, category), runs=len(rows),
                                       users=len({r[3] for r in rows if r[3]}),
                                       first_seen=team_day(first),
                                       console_path=f"/incidents/known/{ki_id}", regression_of=regression_of,
                                       known_issue=f"KI-{ki_id}", record=record, incident_ids=[r[5] for r in rows])
    enqueue("ticket_l2", f"ticket_l2:{key}", ["prod_support"], subject, html, ref=key)


def on_ticket(ki_id: int) -> set[str]:
    """Users on a known issue's ticket = Users Affected: clicked Raise ticket / Add me, or ran overnight.
    Only they get the ticket's e-mails; everyone else sees the news in GenieGuard when they next run the task."""
    with session_scope() as db:
        asked = set(db.scalars(select(TicketRequest.user_id).join(Incident, Incident.id == TicketRequest.incident_id)
                               .where(Incident.known_issue_id == ki_id, TicketRequest.source == "user",
                                      TicketRequest.status.in_(("pending", "raised", "linked", "handled")))))
        night = set(db.scalars(select(Run.user_id).join(Incident, Incident.run_id == Run.run_id)
                               .where(Incident.known_issue_id == ki_id, Run.mode == "unattended")))
    return {u for u in asked | night if u}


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
    """Jira Done (fixed): one email per affected user – L2's Resolution description, then "fixed, please rerun"."""
    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None:
            return
        per_user: dict[str, set[str]] = {}
        for uid, task in db.execute(select(Run.user_id, Incident.task).join(Incident, Incident.run_id == Run.run_id)
                                    .where(Incident.known_issue_id == ki_id)):
            if uid:
                per_user.setdefault(uid, set()).update({task} if task else set())
        db.expunge(ki)
    ref = ki.jira_key or f"known issue {ki.id}"
    stamp = f"{(ki.resolved_at or ki.last_seen):%Y%m%d%H%M}"
    listed = on_ticket(ki_id)
    for uid, tasks in per_user.items():
        if uid not in listed:
            continue  # not on the ticket: GenieGuard shows "fixed – run again" at their next run
        subject, html = em.fixed_please_rerun_user(key=ref, bot=ki.bot, tasks=sorted(tasks), fix_text=ki.fix_text or "",
                                                   resolution=resolution, ref=ref)
        enqueue("known_issue_resolved", f"known_issue_resolved:{ki_id}:{stamp}:{uid}", [f"user:{uid}"], subject, html,
                ref=ref)
    # Genie team copy: always sent (DEV included), so L2 sees the closure even while user mails are previews
    subject, html = em.ticket_fixed_team(key=ref, bot=ki.bot, title=ki.title, resolution=resolution,
                                         fix_text=ki.fix_text or "", users=len(per_user),
                                         console_path=f"/incidents/known/{ki_id}")
    enqueue("known_issue_resolved_l2", f"known_issue_resolved_l2:{ki_id}:{stamp}", ["prod_support"], subject, html,
            ref=ref)


@_safe
def known_issue_not_fixed(ki_id: int, resolution: str = "") -> None:
    ki, users = _known_issue_users(ki_id)
    if ki is None:
        return
    subject, html = em.closed_not_fixed_team(key=ki.jira_key or f"KI-{ki.id}", bot=ki.bot, title=ki.title,
                                             resolution=resolution, users=len(users),
                                             console_path=f"/incidents/known/{ki_id}")
    enqueue("known_issue_not_fixed", f"known_issue_not_fixed:{ki_id}:{(ki.resolved_at or ki.last_seen):%Y%m%d%H%M}",
            ["prod_support"], subject, html, ref=ki.jira_key)


@_safe
def known_issue_regression(ki_id: int) -> None:
    ki, users = _known_issue_users(ki_id)
    if ki is None:
        return
    subject, html = em.regression_team(key=ki.jira_key or f"KI-{ki.id}", bot=ki.bot, title=ki.title, users=len(users),
                                       console_path=f"/incidents/known/{ki_id}")
    enqueue("known_issue_regression", f"known_issue_regression:{ki_id}:{(ki.resolved_at or ki.last_seen):%Y%m%d%H%M}",
            ["prod_support"], subject, html, ref=ki.jira_key)


@_safe
def incident_rerun_ok(inc_id: int, case: str) -> None:
    """A single incident (no known issue): the user's rerun after the L1 resolution passed – tell Prod Support once.
    case: none (no ticket) | request (ticket request not needed any more) | jira (ticket open – move it to Done)."""
    with session_scope() as db:
        inc = db.get(Incident, inc_id)
        if inc is None:
            return
        tr = db.scalar(select(TicketRequest).where(TicketRequest.incident_id == inc_id))
        d = inc.decision or {}
        key = tr.jira_key if tr is not None else ""
        subject, html = em.incident_rerun_ok_team(
            inc_id=inc_id, bot=inc.bot, task=inc.task or "", title=d.get("title", "") or inc.exception_type,
            category=CATEGORY_LABEL.get(inc.category, inc.category), case=case, key=key,
            proof=(inc.outcome or {}).get("result") == "success", console_path=f"/incidents/{inc_id}")
    enqueue("incident_rerun_ok", f"incident_rerun_ok:{inc_id}", ["prod_support"], subject, html, ref=key or f"INC-{inc_id}")


@_safe
def known_issue_reruns_ok(ki_id: int) -> None:
    """Every affected user reran OK: one team email asking L2 to close (ticket) or decide (no ticket)."""
    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None:
            return
        rc = ki.rerun_check or {}
        top = db.scalar(select(Incident).where(Incident.known_issue_id == ki_id).order_by(Incident.id.desc()).limit(1))
        l1 = (top.decision or {}).get("title", "") if top else ""
        ref = ki.jira_key or f"KI-{ki.id}"
        ids = list(db.scalars(select(Incident.id).where(Incident.known_issue_id == ki_id)))
        subject, html = em.reruns_ok_team(key=ref, ki_ref=f"KI-{ki.id}", incident_ids=ids, bot=ki.bot, title=ki.title,
                                          users=rc.get("users", 0),
                                          runs=rc.get("runs", 0), tasks=rc.get("tasks", 0), has_ticket=bool(ki.jira_key),
                                          l1_title=l1, console_path=f"/incidents/known/{ki_id}",
                                          intermittent=bool(rc.get("intermittent")))
        tag = rc.get("at", "")[:16]
    enqueue("known_issue_reruns_ok", f"known_issue_reruns_ok:{ki_id}:{tag}", ["prod_support"], subject, html, ref=ref)


@_safe
def known_issue_reruns_reverted(ki_id: int) -> None:
    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None:
            return
        ref = ki.jira_key or f"KI-{ki.id}"
        subject, html = em.reruns_reverted_team(key=ref, bot=ki.bot, title=ki.title,
                                                console_path=f"/incidents/known/{ki_id}")
    enqueue("known_issue_reruns_reverted", f"known_issue_reruns_reverted:{ki_id}:{utcnow():%Y%m%d%H%M}",
            ["prod_support"], subject, html, ref=ref)


# ── known issue in testing ────────────────────────────────────────────────────────────
def _testing_ctx(ki_id: int):
    from genie_ai import ki_testing

    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None:
            return None, None
        p = ki_testing.progress(db, ki)
        db.expunge(ki)
    return ki, p


@_safe
def known_issue_testing(ki_id: int) -> None:
    """In Testing: ONE email per affected user (all their tasks in it), one team email."""
    ki, p = _testing_ctx(ki_id)
    if ki is None:
        return
    ref, rnd = ki.jira_key or f"KI-{ki.id}", p["round"]
    listed = on_ticket(ki_id)
    for r in p["rows"]:
        if r["user_id"] not in listed:
            continue  # not on the ticket: GenieGuard shows "a fix is ready" at their next run
        subject, html = em.testing_ready_user(key=ref, bot=ki.bot, tasks=r["tasks"], fix_text=ki.fix_text or "", ref=ref)
        enqueue("ki_testing", f"ki_testing:{ki_id}:{rnd}:{r['user_id']}", [f"user:{r['user_id']}"], subject, html,
                ref=ref)
    subject, html = em.testing_started_team(key=ref, bot=ki.bot, title=ki.title, fix_text=ki.fix_text or "",
                                            users=p["users"], round_no=rnd, console_path=f"/incidents/known/{ki_id}")
    enqueue("ki_testing_l2", f"ki_testing_l2:{ki_id}:{rnd}", ["prod_support"], subject, html, ref=ref)


@_safe
def known_issue_testing_failed(ki_id: int, user_id: str) -> None:
    ki, p = _testing_ctx(ki_id)
    if ki is None:
        return
    ref, rnd = ki.jira_key or f"KI-{ki.id}", p["round"]
    row = next((r for r in p["rows"] if r["user_id"] == user_id), None)
    task = (row or {}).get("tasks", [""])[0] if row and row["tasks"] else ""
    if user_id and user_id in on_ticket(ki_id):
        subject, html = em.testing_failed_user(key=ref, bot=ki.bot, task=task, ref=ref)
        enqueue("ki_testing_failed_user", f"ki_testing_failed_user:{ki_id}:{rnd}:{user_id}", [f"user:{user_id}"],
                subject, html, ref=ref)
    subject, html = em.testing_failed_team(key=ref, bot=ki.bot, title=ki.title, task=task, failed=p["failed"],
                                           ok=p["passed"], waiting=p["waiting"],
                                           console_path=f"/incidents/known/{ki_id}")
    enqueue("ki_testing_failed", f"ki_testing_failed:{ki_id}:{rnd}:{user_id or 'unknown'}", ["prod_support"],
            subject, html, ref=ref)


@_safe
def known_issue_testing_passed(ki_id: int) -> None:
    ki, p = _testing_ctx(ki_id)
    if ki is None:
        return
    ref = ki.jira_key or f"KI-{ki.id}"
    started = p["started_at"][:10] if p["started_at"] else ""
    subject, html = em.testing_passed_team(key=ref, bot=ki.bot, title=ki.title, users=p["users"], ok=p["passed"],
                                           runs=p["clean_reruns"], tasks=p["tasks"], started=started,
                                           console_path=f"/incidents/known/{ki_id}")
    enqueue("ki_testing_passed", f"ki_testing_passed:{ki_id}:{p['round']}", ["prod_support"], subject, html, ref=ref)


@_safe
def known_issue_testing_reminder(ki_id: int, user_ids: list[str], manual: bool = False) -> None:
    ki, p = _testing_ctx(ki_id)
    if ki is None:
        return
    ref = ki.jira_key or f"KI-{ki.id}"
    tasks = {r["user_id"]: r["tasks"] for r in p["rows"]}
    tag = f"manual{utcnow():%Y%m%d}" if manual else "auto"
    listed = on_ticket(ki_id)
    for uid in [u for u in user_ids if u in listed]:
        subject, html = em.testing_reminder_user(key=ref, bot=ki.bot, tasks=tasks.get(uid, []), ref=ref)
        enqueue("ki_testing_reminder", f"ki_testing_reminder:{ki_id}:{p['round']}:{tag}:{uid}", [f"user:{uid}"],
                subject, html, ref=ref)


@_safe
def known_issue_testing_overdue(ki_id: int, days: int) -> None:
    ki, p = _testing_ctx(ki_id)
    if ki is None:
        return
    ref = ki.jira_key or f"KI-{ki.id}"
    subject, html = em.testing_overdue_team(key=ref, bot=ki.bot, title=ki.title, ok=p["passed"], waiting=p["waiting"],
                                            users=p["users"], days=days, console_path=f"/incidents/known/{ki_id}")
    enqueue("ki_testing_overdue", f"ki_testing_overdue:{ki_id}:{p['round']}", ["prod_support"], subject, html, ref=ref)
