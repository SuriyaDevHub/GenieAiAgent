"""L2's "My Work": one list of everything waiting for a person, wherever it lives in the console.

Each item says what it is, why it is here, how urgent it is and where the one main action is. The list is
computed on each call from the tables that already hold the state – nothing is stored except who claimed what.
No user IDs, no log text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select

from genie_ai.db import (
    AiSuggestion,
    CodeFinding,
    DependencyIncident,
    Incident,
    KbArticle,
    KnownIssue,
    Notification,
    Run,
    TicketRequest,
    WorkClaim,
    audit,
    session_scope,
    utcnow,
)

URGENT_BELOW = 30  # priority under this = "Urgent"
CLAIM_DAYS = 7

GROUPS = {
    "tickets": "Tickets & SLA",
    "known": "Known issues",
    "incidents": "Incidents",
    "knowledge": "Knowledge",
    "findings": "Findings",
    "service": "Service",
}

# known issue status -> (priority, title, why, action label)
KI_WORK = {
    "regression": (20, "Came back after {jira} was closed", "The same error is back after the fix. Users were told "
                   "Genie support is on it.", "Reopen or raise a new ticket"),
    "testing_failed": (22, "Fix did not work for a user", "A user's rerun failed while {jira} is In Testing.",
                       "Review the rerun results"),
    "proposed": (35, "Confirm the group", "{runs} run(s) of {users} user(s) were grouped as one problem.",
                 "Confirm or split"),
    "closed_not_fixed": (38, "Jira closed without a fix", "{jira} was closed as not fixed – decide what happens next.",
                         "Decide next step"),
    "ready_to_close": (39, "Move {jira} to Done", "Every affected user's rerun passed after the fix.", "Move to Done"),
    "l1_resolved": (41, "Every user reran OK", "The L1 resolution worked for all affected users.",
                    "Close or raise Jira for the record"),
    "reruns_ok": (41, "Every user reran OK", "The L1 resolution worked for all affected users.",
                  "Close or raise Jira for the record"),
}


def _aware(d: datetime | None) -> datetime | None:
    return d if d is None or d.tzinfo else d.replace(tzinfo=UTC)


def _iso(d: datetime | None) -> str | None:
    d = _aware(d)
    return d.isoformat() if d else None


def _item(key: str, group: str, priority: int, title: str, why: str, action: str, to: str,
          since: datetime | None = None, due: str | None = None, ref: str = "") -> dict:
    return {"key": key, "group": group, "group_label": GROUPS[group], "priority": priority,
            "urgent": priority < URGENT_BELOW, "title": title, "why": why, "action": action, "to": to,
            "since": _iso(since), "due": due, "ref": ref}


def _sla_items() -> list[dict]:
    from genie_ai import sla

    out = []
    for t in sla.board(60)["tickets"]:
        if t["status_category"] == "done":
            continue
        for which, label in (("pickup", "picked up"), ("update", "updated or closed")):
            st = t[which]["state"]
            if st not in ("breached", "at_risk"):
                continue
            out.append(_item(
                f"sla:{t['key']}:{which}", "tickets", 10 if st == "breached" else 25,
                f"{t['key']} {'missed' if st == 'breached' else 'is close to'} its SLA",
                f"{t['bot']}{' – ' + t['task'] if t['task'] else ''}: must be {label} by "
                f"{t[which]['due'][:16].replace('T', ' ')} UTC. {t['summary'][:120]}",
                "Open in Jira" if which == "pickup" else "Update the ticket", "/tickets/sla",
                due=t[which]["due"], ref=t["key"]))
            break  # one card per ticket: the more urgent clock
    return out


def items() -> list[dict]:
    now = utcnow()
    out: list[dict] = []
    try:
        out += _sla_items()
    except Exception:  # noqa: BLE001 – the inbox must still load when the SLA board cannot
        pass
    with session_scope() as db:
        for d in db.scalars(select(DependencyIncident).where(DependencyIncident.state == "OPEN")):
            out.append(_item(f"outage:{d.id}", "service", 15, f"{d.dependency_id} is down",
                             "Runs that need this system fail; users get the outage message.",
                             "Check or end the outage", "/incidents/outages", d.opened_at))

        # known issues waiting for L2
        stats = {k: (r, u) for k, r, u in db.execute(
            select(Incident.known_issue_id, func.count(Incident.id), func.count(func.distinct(Run.user_id)))
            .join(Run, Run.run_id == Incident.run_id).where(Incident.known_issue_id.is_not(None))
            .group_by(Incident.known_issue_id)).all()}
        for k in db.scalars(select(KnownIssue).where(KnownIssue.status.in_(list(KI_WORK) + ["confirmed"]))):
            runs, users = stats.get(k.id, (0, 0))
            if k.status == "confirmed":
                if k.jira_key:
                    continue  # with L2 in Jira: the SLA cards cover it
                if k.needs_check:  # grouped by similar wording (medium confidence)
                    pr, title, why, action = (33, "Check the grouping", "{runs} run(s) of {users} user(s) were "
                                              "grouped because the errors read alike.", "Keep or split")
                elif k.confirmed_by == "auto":  # high confidence: users are told already; a ticket follows by itself
                    pr, title, why, action = (45, "New known problem", "{runs} run(s) of {users} user(s) were grouped "
                                              "automatically – no Jira ticket yet.", "Review or raise Jira ticket")
                else:
                    pr, title, why, action = (37, "Raise the Jira ticket", "Confirmed by L2 but no Jira ticket yet.",
                                              "Raise Jira ticket")
            else:
                pr, title, why, action = KI_WORK[k.status]
            fmt = {"jira": k.jira_key or "the ticket", "runs": runs, "users": users}
            out.append(_item(f"ki:{k.id}", "known", pr, f"KI-{k.id} · {k.bot}: " + title.format(**fmt),
                             f"{k.title[:120]} — " + why.format(**fmt), action.format(**fmt),
                             f"/incidents/known/{k.id}", k.last_seen, ref=f"KI-{k.id}"))

        # single incidents (not in a known issue) waiting for L2
        live = (select(Incident).join(Run, Run.run_id == Incident.run_id)
                .where(Run.origin != "replay", Incident.known_issue_id.is_(None)))
        for i in db.scalars(live.where(Incident.state == "FIX_FAILED").order_by(Incident.id.desc()).limit(100)):
            out.append(_item(f"inc:{i.id}", "incidents", 30, f"#{i.id} · {i.bot} – {i.task or 'task'}: rerun failed",
                             "The user reran after the L1 resolution and it failed again.", "Decide next step",
                             f"/incidents/{i.id}", i.updated_at, ref=f"#{i.id}"))
        review = or_(Incident.state == "DIAGNOSED",  # an L2 split: the old group's answer may not fit this run
                     and_(Incident.ki_removed_from.is_not(None),
                          Incident.state.not_in(["RESOLVED", "CLOSED", "TICKET_RESOLVED", "FIX_FAILED"])))
        for i in db.scalars(live.where(review, Incident.review_verdict == "")
                            .order_by(Incident.id.desc()).limit(200)):
            title = ((i.decision or {}).get("title") or i.category or "").strip()
            removed = f" Removed from KI-{i.ki_removed_from} by L2." if i.ki_removed_from else ""
            out.append(_item(f"inc:{i.id}", "incidents", 40, f"#{i.id} · {i.bot} – {i.task or 'task'}: check the answer",
                             f"{title[:120]}.{removed}", "Check the L1 resolution", f"/incidents/{i.id}",
                             i.created_at, ref=f"#{i.id}"))

        # tickets users asked for (not covered by a known issue)
        for tr, i in db.execute(select(TicketRequest, Incident).join(Incident, Incident.id == TicketRequest.incident_id)
                                .where(TicketRequest.status.in_(["pending", "failed"]))).all():
            failed = tr.status == "failed"
            out.append(_item(f"tr:{tr.id}", "tickets", 32 if failed else 36,
                             f"#{i.id} · {i.bot}: {'ticket could not be created' if failed else 'user asked for a ticket'}",
                             "Creating the Jira ticket failed – check the message and retry." if failed else
                             f"Urgency {tr.urgency}. Raise it or tell the user why not.",
                             "Retry the ticket" if failed else "Raise the ticket", f"/incidents/{i.id}",
                             getattr(tr, "created_at", None) or i.created_at, ref=f"#{i.id}"))

        # learning and findings – one card each, or one card for a whole pile
        sug = db.scalar(select(func.count()).select_from(AiSuggestion).where(AiSuggestion.status == "pending")) or 0
        if sug:
            out.append(_item("suggestions", "knowledge", 50, f"{sug} AI answer(s) worked – make them permanent?",
                             "The user's rerun passed after an AI answer. Approve to make it a rule / KB fix.",
                             "Review AI suggestions", "/incidents/suggestions"))
        kb = db.scalar(select(func.count()).select_from(KbArticle).where(
            KbArticle.status.in_(["review", "revalidate"]) |
            (KbArticle.needs_check.is_(True) & KbArticle.status.not_in(["retired", "rejected"])))) or 0
        if kb:
            out.append(_item("kb-review", "knowledge", 55, f"{kb} knowledge article(s) to review",
                             "One article per problem, built from Jira tickets. Publishing one lets it answer users.",
                             "Review articles", "/kb/review"))
        for f in db.scalars(select(CodeFinding).where(CodeFinding.status == "new").order_by(CodeFinding.id.desc()).limit(50)):
            data = (f.kind or "code") == "data"
            out.append(_item(f"finding:{f.id}", "findings", 62 if data else 60,
                             f"{'Data warning' if data else 'Code finding'} · {f.bot}: {f.message[:90]}",
                             "New warning from the bot logs – the run itself completed.",
                             "Acknowledge or raise Jira",
                             f"/incidents/{'data-warnings' if data else 'code-findings'}/{f.id}",
                             getattr(f, "last_seen", None), ref=f"F-{f.id}"))
        mails = db.scalar(select(func.count()).select_from(Notification).where(
            Notification.status == "failed", Notification.created_at >= now - timedelta(days=7))) or 0
        if mails:
            out.append(_item("mail-failed", "service", 70, f"{mails} e-mail(s) failed in the last 7 days",
                             "Users or the team may not have been told.", "Check e-mails", "/incidents/notifications"))
    try:
        from genie_ai.api.routers.plain import review as wording

        bad = wording()["failing"]
        if bad:
            out.append(_item("wording", "knowledge", 75, f"{bad} user text(s) too technical",
                             "Business Ops users will read these. Reword or allow the word.", "Fix the wording",
                             "/intake/wording"))
    except Exception:  # noqa: BLE001
        pass
    out.sort(key=lambda x: (x["priority"], x["since"] or ""))
    return out


def listing(user: str) -> dict:
    rows = items()
    with session_scope() as db:
        old = utcnow() - timedelta(days=CLAIM_DAYS)
        claims = {}
        for c in db.scalars(select(WorkClaim)):
            if _aware(c.claimed_at) < old:
                db.delete(c)
            else:
                claims[c.key] = (c.user, _iso(c.claimed_at))
    for r in rows:
        who, at = claims.get(r["key"], ("", None))
        r["claimed_by"], r["claimed_at"], r["mine"] = who, at, who == user
    counts = {g: sum(1 for r in rows if r["group"] == g) for g in GROUPS}
    return {"items": rows, "counts": counts, "urgent": sum(1 for r in rows if r["urgent"]),
            "mine": sum(1 for r in rows if r["mine"]), "total": len(rows), "groups": GROUPS}


def claim(key: str, user: str, take_over: bool = False) -> dict:
    key = key.strip()[:80]
    if not key:
        raise ValueError("Missing item")
    with session_scope() as db:
        c = db.get(WorkClaim, key)
        if c is not None and c.user != user and not take_over:
            raise ValueError(f"Already taken by {c.user}")
        prev = c.user if c is not None else ""
        if c is None:
            db.add(WorkClaim(key=key, user=user, claimed_at=utcnow()))
        else:
            c.user, c.claimed_at = user, utcnow()
        audit(db, user, "work.claimed", "work", key, previous=prev)
    return {"key": key, "claimed_by": user}


def release(key: str, user: str) -> dict:
    with session_scope() as db:
        c = db.get(WorkClaim, key)
        if c is not None:
            db.delete(c)
            audit(db, user, "work.released", "work", key, previous=c.user)
    return {"key": key, "claimed_by": ""}
