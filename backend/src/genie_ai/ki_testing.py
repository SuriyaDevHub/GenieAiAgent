"""In Testing: L2 writes L2 RCA / L2 Resolution in the ticket and moves it to "In Testing" (instead of Done).

  1. Jira "In Testing" seen by the sync → the known issue goes `in_testing` (a new round). Its open incidents wait for
     their user's rerun, each affected user gets ONE email ("fix ready – please rerun") however many incidents they
     had, the Genie team gets one email and Jira one counts-only comment.
  2. Reruns are followed per user and task (the next log, or GenieGuard's outcome):
       • a clean rerun          → that user/task passed
       • the same error again   → `testing_failed`: team alerted at once, the user told "support knows"; the ticket
                                   stays In Testing (L2 moves it back – the service never changes a ticket's status)
  3. Every user passed → `ready_to_close`: the team is asked to move the ticket to Done, with the rerun numbers.
  4. Users still waiting → one reminder email after N business days; the team is told after M business days and
     closes the ticket by hand.
  5. L2 moves the ticket to Done → the known issue is resolved quietly (users were already emailed). Moved back out of
     In Testing (not Done) → the known issue is confirmed again; the next In Testing starts a new round.

Settings live in the database (control "ki_testing") so no restart or .env change is needed.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from genie_ai.db import ControlSetting, Incident, KnownIssue, Run, audit, session_scope, utcnow
from genie_ai.masking.masker import get_masker

log = logging.getLogger(__name__)
TESTING = ("in_testing", "testing_failed", "ready_to_close")
KEY = "ki_testing"
DEFAULTS = {"testing_statuses": ["In Testing"], "reminder_business_days": 1, "team_notice_business_days": 2}
PASS_RESULTS = ("success", "clean_run")
SIBLING = "same user and task rerun"  # an older incident covered by the user's rerun (not a rerun itself)


# ── settings ──────────────────────────────────────────────────────────────────────────
def settings() -> dict:
    with session_scope() as s:
        row = s.get(ControlSetting, KEY)
        v = dict(DEFAULTS)
        if row and isinstance(row.value, dict):
            v.update({k: row.value[k] for k in DEFAULTS if k in row.value})
    return v


def set_settings(values: dict, actor: str) -> dict:
    new = settings()
    if "testing_statuses" in values and values["testing_statuses"] is not None:
        names = [str(x).strip()[:60] for x in values["testing_statuses"] if str(x).strip()]
        if not names or len(names) > 5:
            raise ValueError("give 1 to 5 Jira status names")
        new["testing_statuses"] = names
    for k, lo, hi in (("reminder_business_days", 1, 10), ("team_notice_business_days", 1, 15)):
        if k in values and values[k] is not None:
            v = int(values[k])
            if not lo <= v <= hi:
                raise ValueError(f"{k} must be between {lo} and {hi}")
            new[k] = v
    if new["team_notice_business_days"] < new["reminder_business_days"]:
        raise ValueError("the team notice cannot come before the user reminder")
    with session_scope() as s:
        row = s.get(ControlSetting, KEY) or ControlSetting(key=KEY)
        old = dict(row.value or {})
        row.value, row.updated_by = new, actor
        s.merge(row)
        audit(s, actor, "ki_testing.settings_changed", "control", KEY, old=old, new=new)
    return new


def is_testing_status(name: str, cfg: dict | None = None) -> bool:
    names = {n.strip().lower() for n in (cfg or settings())["testing_statuses"]}
    return bool(name) and name.strip().lower() in names


def _aware(d):
    if d is None:
        return None
    if isinstance(d, str):
        d = datetime.fromisoformat(d)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _started(ki: KnownIssue) -> datetime | None:
    return _aware((ki.testing or {}).get("started_at"))


def _in_round(inc: Incident, started: datetime | None) -> bool:
    return bool(started and inc.wait_from and _aware(inc.wait_from) >= started - timedelta(seconds=1))


# ── progress ──────────────────────────────────────────────────────────────────────────
def progress(db, ki: KnownIssue) -> dict:
    """Per user: passed (every task they had rerun cleanly), failed (the error came back), or waiting."""
    t = ki.testing or {}
    started = _started(ki)
    failed = dict(t.get("failed") or {})
    users: dict[str, dict] = {}
    for inc, uid in db.execute(select(Incident, Run.user_id).join(Run, Run.run_id == Incident.run_id)
                               .where(Incident.known_issue_id == ki.id)).all():
        if not uid:
            continue
        if _in_round(inc, started):
            e = users.setdefault(uid, {"tasks": {}, "last": None})
            g = e["tasks"].setdefault(inc.task or "", {"ok": False, "failed": False})
            res = (inc.outcome or {}).get("result")
            if res in PASS_RESULTS:
                g["ok"] = True
                e["last"] = max(filter(None, [e["last"], (inc.outcome or {}).get("at")]), default=None)
            elif res == "failed":
                g["failed"] = True
                failed.setdefault(uid, (inc.outcome or {}).get("at") or "")
        elif started and _aware(inc.created_at) > started and ki.status in TESTING:
            failed.setdefault(uid, inc.created_at.isoformat())  # a new failure during testing (any user)
            users.setdefault(uid, {"tasks": {}, "last": None})["tasks"].setdefault(inc.task or "", {"ok": False,
                                                                                                    "failed": True})
    rows = []
    for uid, e in users.items():
        state = "failed" if uid in failed else \
            "passed" if e["tasks"] and all(g["ok"] for g in e["tasks"].values()) else "waiting"
        rows.append({"user_id": uid, "state": state, "tasks": sorted(e["tasks"]), "passed_at": e["last"],
                     "failed_at": failed.get(uid)})
    n = {s: sum(1 for r in rows if r["state"] == s) for s in ("passed", "failed", "waiting")}
    runs = sum(1 for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki.id))
               if _in_round(inc, started) and (inc.outcome or {}).get("result") in PASS_RESULTS
               and (inc.outcome or {}).get("trigger") != SIBLING)
    return {"round": t.get("round", 0), "started_at": t.get("started_at"), "users": len(rows), **n,
            "clean_reruns": runs, "tasks": len({x for r in rows for x in r["tasks"]}),
            "reminded_at": t.get("reminded_at"), "ready_at": t.get("ready_at"), "overdue_at": t.get("overdue_at"),
            "rows": sorted(rows, key=lambda r: ({"failed": 0, "waiting": 1, "passed": 2}[r["state"]], r["user_id"]))}


# ── Jira status changes (called from the Jira sync) ───────────────────────────────────
def on_jira_testing(key: str, description: str = "", fresh: bool = True) -> list[int]:
    """The ticket is in "In Testing". `fresh` = it has just moved there (a failed round may then start again)."""
    from genie_ai.kb.description_sections import normalize_layout, split_sections
    from genie_ai.kb.preprocess import clean_jira_markup

    eligible = ("confirmed", "regression") + (("testing_failed", "ready_to_close") if fresh else ())
    sec = split_sections(clean_jira_markup(normalize_layout(description))) if description else None
    fix_text = get_masker().mask(sec.resolution).text[:2000] if sec and sec.resolution else ""
    now = utcnow()
    with session_scope() as db:
        ids = list(db.scalars(select(KnownIssue.id).where(KnownIssue.jira_key == key,
                                                          KnownIssue.status.in_(eligible))))
        for ki_id in ids:
            ki = db.get(KnownIssue, ki_id)
            rnd = int((ki.testing or {}).get("round", 0)) + 1
            ki.testing = {"round": rnd, "started_at": now.isoformat(), "failed": {}}
            ki.status, ki.regression = "in_testing", False
            if fix_text:
                ki.fix_text = fix_text
            n = 0
            for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id,
                                                         Incident.state.notin_(["RESOLVED", "CLOSED"]))):
                inc.state, inc.wait_from, inc.outcome = "TICKET_RESOLVED", now, None
                inc.closed_reason, inc.closed_at = "", None
                n += 1
            audit(db, "system", "known_issue.in_testing", "known_issue", ki_id, jira_key=key, round=rnd,
                  incidents=n, fix_text=bool(fix_text))
    from genie_ai.intake.processor import update_status_for_known_issue
    from genie_ai.notify import events

    for ki_id in ids:
        events.known_issue_testing(ki_id)
        _comment(ki_id, "started")
        _safe_status(update_status_for_known_issue, ki_id, "testing")
    return ids


def _safe_status(fn, *args) -> None:
    try:
        fn(*args)
    except Exception as e:  # noqa: BLE001 – GenieGuard's status file is best effort; the emails already went out
        log.warning("GenieGuard status not updated: %s", type(e).__name__)


def on_jira_left_testing(key: str) -> list[int]:
    """Moved back out of In Testing without Done (e.g. In Progress after a failed rerun): L2 is reworking the fix."""
    with session_scope() as db:
        ids = list(db.scalars(select(KnownIssue.id).where(KnownIssue.jira_key == key,
                                                          KnownIssue.status.in_(TESTING))))
        for ki_id in ids:
            ki = db.get(KnownIssue, ki_id)
            ki.status = "confirmed"
            ki.testing = {**(ki.testing or {}), "ended_at": utcnow().isoformat(), "ended": "moved back"}
            for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki_id,
                                                         Incident.state == "TICKET_RESOLVED")):
                inc.state, inc.wait_from = "TICKET_RAISED", None
            audit(db, "system", "known_issue.testing_ended", "known_issue", ki_id, jira_key=key)
    from genie_ai.intake.processor import update_status_for_known_issue

    for ki_id in ids:
        _safe_status(update_status_for_known_issue, ki_id, "waiting")
    return ids


def on_done(db, ki: KnownIssue, fixed: bool) -> None:
    """Done after testing: users were already asked to rerun, so no new user emails. Inside the caller's session."""
    now = utcnow()
    ki.status = "resolved" if fixed else "closed_not_fixed"
    if fixed:
        ki.fix_closed_at = now
    ki.testing = {**(ki.testing or {}), "ended_at": now.isoformat(), "ended": "done"}
    for inc in db.scalars(select(Incident).where(Incident.known_issue_id == ki.id,
                                                 Incident.state == "TICKET_RESOLVED")):
        inc.state, inc.closed_at = "CLOSED", now
        inc.closed_reason = "ticket closed by L2 after testing" if fixed else "ticket closed without a fix"


# ── failures ──────────────────────────────────────────────────────────────────────────
def record_failure(db, ki: KnownIssue, inc: Incident, user_id: str) -> bool:
    """A same-error run during testing (inside attach()'s session). True = notify after the commit."""
    started = _started(ki)
    if ki.status not in TESTING or not started or _aware(inc.created_at) <= started:
        return False
    t = dict(ki.testing or {})
    failed = dict(t.get("failed") or {})
    new_user = bool(user_id) and user_id not in failed
    if user_id:
        failed.setdefault(user_id, inc.created_at.isoformat())
    t["failed"] = failed
    ki.testing, ki.status = t, "testing_failed"
    inc.state = "FIX_FAILED"
    audit(db, "system", "known_issue.testing_failed", "known_issue", ki.id, incident=inc.id, round=t.get("round"))
    return new_user


def status_info(ki: KnownIssue) -> dict:
    """What GenieGuard / the run status shows for a failure while the fix is in testing."""
    return {"id": ki.id, "jira_key": ki.jira_key, "status": "Fix in testing – this run failed, support informed",
            "workaround": ki.workaround, "testing": True,
            "message": f"A fix for this known issue ({ki.jira_key}) is being tested and this run still failed. "
                       "Genie L2 support has been told automatically – you do not need to raise a ticket."}


# ── periodic check (worker) ───────────────────────────────────────────────────────────
def tick(now: datetime | None = None) -> dict:
    from genie_ai.notify import events
    from genie_ai.sla import add_business_days

    now = now or utcnow()
    cfg = settings()
    todo: list[tuple[str, int, object]] = []
    with session_scope() as db:
        for ki in db.scalars(select(KnownIssue).where(KnownIssue.status.in_(TESTING))):
            started = _started(ki)
            if not started:
                continue
            _settle_siblings(db, ki, started)
            p = progress(db, ki)
            t = dict(ki.testing or {})
            for r in p["rows"]:
                if r["state"] == "failed" and r["user_id"] not in (t.get("failed") or {}):
                    t.setdefault("failed", {})[r["user_id"]] = r["failed_at"] or now.isoformat()
                    todo.append(("failed", ki.id, r["user_id"]))
            if t.get("failed") and ki.status != "testing_failed":
                ki.status = "testing_failed"
            elif ki.status == "in_testing" and p["users"] and p["passed"] == p["users"]:
                ki.status, t["ready_at"] = "ready_to_close", now.isoformat()
                audit(db, "system", "known_issue.testing_passed", "known_issue", ki.id, round=t.get("round"),
                      users=p["users"], clean_reruns=p["clean_reruns"])
                todo.append(("passed", ki.id, None))
            if ki.status == "in_testing" and p["waiting"]:
                if not t.get("reminded_at") and now >= add_business_days(started, cfg["reminder_business_days"]):
                    t["reminded_at"] = now.isoformat()
                    todo.append(("remind", ki.id, [r["user_id"] for r in p["rows"] if r["state"] == "waiting"]))
                if not t.get("overdue_at") and now >= add_business_days(started, cfg["team_notice_business_days"]):
                    t["overdue_at"] = now.isoformat()
                    todo.append(("overdue", ki.id, cfg["team_notice_business_days"]))
            ki.testing = t
    for kind, ki_id, arg in todo:
        if kind == "failed":
            events.known_issue_testing_failed(ki_id, arg)
            _comment(ki_id, "failed")
        elif kind == "passed":
            events.known_issue_testing_passed(ki_id)
            _comment(ki_id, "passed")
        elif kind == "remind":
            events.known_issue_testing_reminder(ki_id, arg)
        elif kind == "overdue":
            events.known_issue_testing_overdue(ki_id, arg)
    return {"events": len(todo)}


def _settle_siblings(db, ki: KnownIssue, started: datetime) -> None:
    """One clean rerun of a user's task covers all of that user's waiting incidents of the same task."""
    rows = db.execute(select(Incident, Run.user_id).join(Run, Run.run_id == Incident.run_id)
                      .where(Incident.known_issue_id == ki.id)).all()
    ok = {(u, i.task) for i, u in rows if _in_round(i, started) and (i.outcome or {}).get("result") in PASS_RESULTS}
    for i, u in rows:
        if (u, i.task) in ok and i.state == "TICKET_RESOLVED" and _in_round(i, started) \
                and not (i.outcome or {}).get("result"):
            i.state = "RESOLVED"
            i.outcome = {"result": "success", "trigger": SIBLING, "at": utcnow().isoformat()}


def send_reminder(ki_id: int, actor: str) -> int:
    """L2's "Send reminder" button: one more email to the users still waiting (once per day)."""
    from genie_ai.notify import events

    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None or ki.status != "in_testing":
            raise ValueError("Only a known issue in testing can send reminders")
        waiting = [r["user_id"] for r in progress(db, ki)["rows"] if r["state"] == "waiting"]
        audit(db, actor, "known_issue.testing_reminder", "known_issue", ki_id, users=len(waiting))
    events.known_issue_testing_reminder(ki_id, waiting, manual=True)
    return len(waiting)


def _comment(ki_id: int, what: str) -> None:
    """One counts-only Jira comment per step – never user IDs, never a status change."""
    from genie_ai.config import get_settings

    if not get_settings().jira_enabled:
        return
    with session_scope() as db:
        ki = db.get(KnownIssue, ki_id)
        if ki is None or not ki.jira_key:
            return
        p, key = progress(db, ki), ki.jira_key
    text = {
        "started": f"Genie Pulse – In Testing (round {p['round']}): {p['users']} affected user(s) were asked to rerun. "
                   "Reruns are followed automatically.",
        "failed": f"Genie Pulse – a rerun FAILED with the same error during testing (round {p['round']}): "
                  f"{p['passed']} passed, {p['failed']} failed, {p['waiting']} waiting. The status is not changed – "
                  "move the ticket back if the fix needs rework.",
        "passed": f"Genie Pulse – all {p['users']} affected user(s) passed ({p['clean_reruns']} clean rerun(s), "
                  f"{p['tasks']} task(s)). Ready to move to Done – please close the ticket.",
    }[what] + " (Counts only.)"
    try:
        from genie_ai.connectors.jira import JiraClient

        JiraClient().comment(key, text)
    except Exception as e:  # noqa: BLE001 – the comment is informational
        log.warning("testing comment on %s failed: %s", key, type(e).__name__)
