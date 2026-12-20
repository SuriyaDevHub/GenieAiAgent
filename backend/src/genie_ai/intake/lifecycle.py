"""Incident lifecycle after the diagnosis: L2 decision → waiting for the rerun → resolved / advice did not fix it.

- An L2 decision never closes an incident: it waits for the rerun of the same task (WAIT_DAYS).
- A successful rerun resolves it; a failed one moves it to "Advice did not fix it" – even if someone closed it by hand
  within WAIT_DAYS.
- No rerun within WAIT_DAYS → closed automatically as "no rerun".
- Runs from the bot log folder have no GenieGuard to report the rerun, so the next log of the same bot, task and user
  is the rerun: a log without an error = success, the same error again = failed.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from genie_ai.db import Incident, Run, VerifiedAnswer, audit, session_scope, utcnow

log = logging.getLogger(__name__)

WAIT_DAYS = 2
WAITING = ("AWAITING_RERUN", "TICKET_RESOLVED")
CHECKABLE = ("DIAGNOSED", "AWAITING_RERUN", "TICKET_RESOLVED", "CLOSED")  # states the next run can still settle
NO_RERUN = f"No rerun within {WAIT_DAYS} days"
CLEAN_RUN = "Clean run – the user had not seen the advice"  # DEV / shadow: not proof that the advice worked
SUPERSEDED = "Superseded"  # an older pending incident of the same user + task
RECOVERED = "Worked on rerun – no fix released"  # ran OK while an L2 ticket is open: the user is recovered
QUIET_BUSINESS_DAYS = 2  # every affected user recovered and no new failure for this long → "looks intermittent"
STATUS_BUCKETS = {
    "open": ("DIAGNOSED", "FIX_FAILED", "TICKET_REQUESTED", "TICKET_RAISED"),
    "waiting": WAITING,
    "resolved": ("RESOLVED",),
    "closed": ("CLOSED",),
}


_NAME_TIME = re.compile(r"_Log_(\d{1,2}[A-Za-z]{3}\d{4} \d{1,2}\.\d{2}\.\d{2}_[AP]M)")


def run_time(value: str | datetime | None, key: str = "") -> datetime | None:
    """A run's start time: ISO text (or datetime) from the run record, else the time in the log file name."""
    if isinstance(value, datetime):
        return _aware(value)
    if value:
        try:
            return _aware(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
        except ValueError:
            pass
    m = _NAME_TIME.search(key.rsplit("/", 1)[-1]) if key else None
    if m:
        try:
            return datetime.strptime(m.group(1), "%d%b%Y %I.%M.%S_%p").replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


class DecisionError(ValueError):
    pass


def _aware(t: datetime | None) -> datetime | None:
    return t.replace(tzinfo=UTC) if t is not None and t.tzinfo is None else t


def reopen_allowed(inc: Incident, now: datetime | None = None) -> bool:
    """A hand-closed incident still takes a failed rerun within WAIT_DAYS (automatic 'no rerun' closes are final)."""
    if inc.state != "CLOSED" or inc.closed_reason == NO_RERUN or (inc.outcome or {}).get("result") == "superseded":
        return False
    closed = _aware(inc.closed_at) or _aware(inc.updated_at)
    return closed is not None and (now or utcnow()) - closed <= timedelta(days=WAIT_DAYS)


def track_answer(s, inc: Incident, result: str) -> None:
    """Count reruns per approved answer: 'not yet proven' until one succeeds; switched off after 3 failures."""
    if not inc.signature or result not in ("success", "failed"):
        return
    va = s.get(VerifiedAnswer, inc.signature)
    if va is None:
        return
    used = inc.source == "verified" or (va.approved_at and _aware(inc.created_at) <= _aware(va.approved_at))
    if not used:
        return
    if result == "success":
        va.proven_count = (va.proven_count or 0) + 1
    else:
        va.failed_count = (va.failed_count or 0) + 1
        if va.failed_count >= 3:
            va.enabled = False  # it must not keep sending users in circles


def decide(incident_id: int, actor: str, decision: str, *, corrected_category: str = "", note: str = "",
           answer: dict | None = None) -> dict:
    """One L2 click: review the diagnosis, optionally save the answer for everyone, then wait for the rerun."""
    from genie_ai.masking.masker import LeakGate
    from genie_ai.triage.knowledge import CATEGORIES

    if decision not in ("reuse", "once", "wrong"):
        raise DecisionError("unknown decision")
    if decision == "wrong" and corrected_category not in CATEGORIES:
        raise DecisionError("Choose the correct category")
    if decision == "reuse" and not answer:
        raise DecisionError("The answer to save is missing")
    if answer:
        if answer.get("category") not in CATEGORIES:
            raise DecisionError("Unknown category")
        if LeakGate().scan(" ".join([answer.get("title", ""), answer.get("message", ""), *answer.get("user_steps", []),
                                     answer.get("technical_summary", "")])):
            raise DecisionError("The answer contains personal data – remove it before saving")
    with session_scope() as s:
        i = s.get(Incident, incident_id)
        if i is None:
            raise DecisionError("Incident not found")
        if answer and not i.signature:
            raise DecisionError("This incident has no error signature, so its answer cannot be reused")
        i.review_verdict = "wrong" if decision == "wrong" else "correct"
        i.corrected_category = corrected_category if decision == "wrong" else ""
        i.reviewed_by, i.reviewed_at, i.review_note = actor, utcnow(), note
        saved = False
        if answer:
            va = s.get(VerifiedAnswer, i.signature) or VerifiedAnswer(signature=i.signature, approved_by=actor)
            new_text = va.answer != answer
            va.bot, va.answer, va.approved_by, va.approved_at, va.enabled = i.bot, answer, actor, utcnow(), True
            if new_text:  # a changed answer has to prove itself again
                va.proven_count, va.failed_count = 0, 0
            s.add(va)
            saved = True
            audit(s, actor, "verified_answer.approved", "signature", i.signature, incident=incident_id,
                  category=answer["category"])
        if i.state in ("DIAGNOSED", "FIX_FAILED"):
            if i.state == "FIX_FAILED" and i.outcome:
                i.outcome = {"previous": i.outcome}
            i.state = "AWAITING_RERUN"
        audit(s, actor, "incident.decided", "incident", incident_id, decision=decision, saved_answer=saved,
              corrected=i.corrected_category)
        return {"id": incident_id, "state": i.state, "verdict": i.review_verdict, "saved_answer": saved}


def expire_waiting(now: datetime | None = None) -> int:
    """Close incidents that waited WAIT_DAYS for a rerun that never came."""
    now = now or utcnow()
    cutoff = now - timedelta(days=WAIT_DAYS)
    n = 0
    from genie_ai.db import KnownIssue
    from genie_ai.ki_testing import TESTING

    with session_scope() as s:
        testing = set(s.scalars(select(KnownIssue.id).where(KnownIssue.status.in_(TESTING))))
        for i in s.scalars(select(Incident).where(Incident.state.in_(["AWAITING_RERUN", "TICKET_RESOLVED"]))):
            if i.known_issue_id in testing:
                continue  # a fix in testing waits for reruns until L2 closes the ticket (reminders, team notice)
            if i.state == "TICKET_RESOLVED" and not i.wait_from:
                continue  # a single ticket resolved before fix tracking existed – L2 closes it
            since = _aware(i.wait_from) or _aware(i.reviewed_at) or _aware(i.created_at)
            if since and since < cutoff and not (i.outcome or {}).get("result"):
                i.state, i.closed_reason, i.closed_at = "CLOSED", NO_RERUN, now
                i.outcome = {**(i.outcome or {}), "result": "not_rerun", "trigger": "timeout", "at": now.isoformat()}
                n += 1
    return n


def repair_stale_pending() -> int:
    """Startup: a user + task with several pending incidents keeps only the latest; older ones are superseded."""
    with session_scope() as s:
        rows = s.execute(select(Incident.bot, Incident.task, Run.user_id, Run.run_id, Run.started_at, Run.source_key,
                                Incident.id).join(Run, Run.run_id == Incident.run_id)
                         .where(Incident.state.in_(PENDING), Run.origin != "replay")).all()
    latest: dict[tuple, tuple] = {}
    for bot, task, uid, rid, st, key, iid in rows:
        if not uid:
            continue
        k = (bot, task or "", uid)
        t = run_time(st, key or "")
        if k not in latest or (t or datetime.min.replace(tzinfo=UTC), iid) > latest[k][0]:
            latest[k] = ((t or datetime.min.replace(tzinfo=UTC), iid), rid, st, key)
    n = 0
    for (bot, task, uid), (_, rid, st, key) in latest.items():
        n += supersede_older(bot, task, uid, rid, st, key or "", why="a later failure of the same task is open")
    if n:
        log.info("startup: %d stale pending incident(s) superseded", n)
    return n


def _in_testing(s, inc: Incident) -> bool:
    if not inc.known_issue_id:
        return False
    from genie_ai.db import KnownIssue
    from genie_ai.ki_testing import TESTING

    ki = s.get(KnownIssue, inc.known_issue_id)
    return ki is not None and ki.status in TESTING


PENDING = ("DIAGNOSED", "AWAITING_RERUN")


def supersede_older(bot: str, task: str, user_id: str, run_id: str, started_at: str | datetime | None,
                    key: str = "", *, keep: tuple[str, ...] = (), why: str = "") -> int:
    """The task ran again: every OLDER pending incident of this user + task is settled, not left waiting.

    The latest one was already settled by the normal rerun check (or is `keep`, e.g. the parent GenieGuard is
    about to report on). Incidents on an open L2 ticket / known issue follow the ticket flow and are left alone.
    Never counts as proof of an answer."""
    started = run_time(started_at, key) or utcnow()
    if not (bot and user_id):
        return 0
    now, n = utcnow(), 0
    with session_scope() as s:
        new_inc = s.scalar(select(Incident.id).where(Incident.run_id == run_id))
        rows = s.execute(select(Incident, Run).join(Run, Run.run_id == Incident.run_id).where(
            Incident.bot == bot, Incident.task == (task or ""), Run.user_id == user_id, Run.run_id != run_id,
            Incident.state.in_(PENDING))).all()
        for i, r in rows:
            if r.run_id in keep or (i.outcome or {}).get("result"):
                continue
            st = run_time(r.started_at, r.source_key or "") or _aware(i.created_at)
            if st and st >= started:
                continue  # a later run (logs can arrive out of order)
            if _with_l2(s, i) or _in_testing(s, i):
                continue  # the ticket decides
            ref = f" (#{new_inc})" if new_inc else ""
            i.state, i.closed_at = "CLOSED", now
            i.closed_reason = f"{SUPERSEDED}{(' – ' + why) if why else ''}{ref}"[:200]
            i.outcome = {**(i.outcome or {}), "result": "superseded", "rerun_run_id": run_id,
                         "by_incident": new_inc, "trigger": "next run", "at": now.isoformat()}
            audit(s, "system", "incident.superseded", "incident", i.id, by_run=run_id, by_incident=new_inc)
            n += 1
    return n


def _with_l2(s, inc: Incident) -> bool:
    """The incident belongs to an open L2 ticket (its own or its known issue's)."""
    from genie_ai.db import KnownIssue, TicketRequest

    if inc.known_issue_id:
        ki = s.get(KnownIssue, inc.known_issue_id)
        if ki is not None and ki.jira_key and ki.status == "confirmed":
            return True
    return bool(s.scalar(select(TicketRequest.id).where(TicketRequest.incident_id == inc.id,
                                                       TicketRequest.jira_key != "").limit(1)))


def advice_reaches_users() -> bool:
    """Only then can a failed rerun mean "the advice did not fix it"."""
    from genie_ai import pilot
    from genie_ai.config import get_settings

    return get_settings().env != "dev" and not pilot.is_shadow()


def repair_false_fix_failed() -> int:
    """One-off at startup: undo "Rerun failed" set by a log that ran before the advice existed (or in DEV / shadow)."""
    fixed = 0
    with session_scope() as s:
        for inc in s.scalars(select(Incident).where(Incident.state == "FIX_FAILED")):
            out = inc.outcome or {}
            if out.get("trigger") != "next log" or out.get("result") != "failed":
                continue
            rerun = s.scalar(select(Run).where(Run.run_id == out.get("rerun_run_id"))) if out.get("rerun_run_id") else None
            st = run_time(rerun.started_at, rerun.source_key or "") if rerun else None
            if st is not None and st > _aware(inc.created_at) and advice_reaches_users():
                continue  # a real rerun after the advice
            inc.state = "AWAITING_RERUN" if inc.review_verdict else "DIAGNOSED"
            inc.outcome = {}
            va = s.get(VerifiedAnswer, inc.signature) if inc.signature else None
            if va is not None and (va.failed_count or 0) > 0 and (
                    inc.source == "verified" or (va.approved_at and _aware(inc.created_at) <= _aware(va.approved_at))):
                va.failed_count -= 1
            audit(s, "system", "incident.repair", "incident", inc.id,
                  note="'Rerun failed' undone: that run started before the advice existed")
            fixed += 1
    if fixed:
        log.info("repaired %d incidents wrongly marked 'Rerun failed'", fixed)
    return fixed + repair_false_success()


def repair_false_success() -> int:
    """One-off at startup: a clean next run recorded as "the advice worked" although the user never saw the advice
    (DEV / shadow), the run started before the advice existed, or an L2 ticket had already taken over."""
    from genie_ai.db import AiSuggestion

    fixed = 0
    with session_scope() as s:
        for inc in s.scalars(select(Incident).where(Incident.state.in_(["RESOLVED", "DIAGNOSED", "AWAITING_RERUN"]))):
            out = inc.outcome or {}
            if out.get("trigger") != "next log" or out.get("result") != "success":
                continue
            rerun = s.scalar(select(Run).where(Run.run_id == out.get("rerun_run_id"))) if out.get("rerun_run_id") else None
            st = run_time(rerun.started_at, rerun.source_key or "") if rerun else None
            ticketed = _with_l2(s, inc)
            if st is not None and st > _aware(inc.created_at) and advice_reaches_users() and not ticketed:
                continue  # a real rerun after advice the user saw
            inc.outcome = {**out, "result": "clean_run"}
            if ticketed:
                inc.state = "DIAGNOSED" if inc.state == "RESOLVED" else inc.state
            else:
                inc.state, inc.closed_reason, inc.closed_at = "CLOSED", CLEAN_RUN, inc.closed_at or utcnow()
            va = s.get(VerifiedAnswer, inc.signature) if inc.signature else None
            if va is not None and (va.proven_count or 0) > 0 and (
                    inc.source == "verified" or (va.approved_at and _aware(inc.created_at) <= _aware(va.approved_at))):
                va.proven_count -= 1
            for sug in s.scalars(select(AiSuggestion).where(AiSuggestion.signature == (inc.signature or ""))):
                if inc.id in (sug.incident_ids or []):
                    sug.incident_ids = [x for x in sug.incident_ids if x != inc.id]
                    sug.proven_count = max(0, (sug.proven_count or 0) - 1)
                    if not sug.incident_ids and sug.status == "pending":
                        sug.status, sug.note = "rejected", "No real rerun proved it (repaired automatically)"
            audit(s, "system", "incident.repair", "incident", inc.id,
                  note="'Advice worked' undone: the user had not seen the advice, or L2 already had a ticket")
            fixed += 1
    if fixed:
        log.info("repaired %d incidents wrongly marked 'advice worked'", fixed)
    return fixed


def settle_from_next_log(bot: str, task: str, user_id: str, run_id: str, started_at: str | datetime | None,
                         signature: str | None, key: str = "") -> int | None:
    """Bot-folder logs: the next log of the same bot/task/user is the rerun of the last failure.

    signature None = the new log has no error (success); same signature = failed; another error = left alone."""
    started_at = run_time(started_at, key)
    if not (bot and user_id and started_at):
        return None
    from genie_ai.intake.followup import apply_outcome

    with session_scope() as s:
        rows = s.execute(select(Incident, Run).join(Run, Run.run_id == Incident.run_id).where(
            Incident.bot == bot, Incident.task == (task or ""), Run.user_id == user_id, Run.run_id != run_id,
            # ticket states too: a clean run there is recorded (clean_run) so a known issue can see "all reruns OK"
            Incident.state.in_((*CHECKABLE, "TICKET_REQUESTED", "TICKET_RAISED"))).order_by(Incident.id.desc())
            .limit(20)).all()
        rows.sort(key=lambda ir: run_time(ir[1].started_at, ir[1].source_key or "") or datetime.min.replace(tzinfo=UTC),
                  reverse=True)
        prev = None
        ticketed = False
        from genie_ai.config import get_settings

        by_file_time = get_settings().env in ("dev", "uat")  # test logs are loaded after the fact: order by log time
        for i, r in rows:
            st = run_time(r.started_at, r.source_key or "")
            if not st or st >= started_at:
                continue  # a later run (logs can be processed out of order)
            if not by_file_time and started_at <= _aware(i.created_at):
                break  # this run started before the advice existed (e.g. old logs loaded later) – not a rerun
            anchor = max(st, _aware(i.wait_from)) if i.wait_from else st  # a released fix restarts the clock
            if not by_file_time and i.wait_from and started_at < _aware(i.wait_from):
                break  # this run happened before the fix – it says nothing about the fix
            # WAIT_DAYS for every rerun (a released fix restarts the clock); after that the run is a new run.
            # Only a known issue whose fix is In Testing keeps waiting (it has its own reminders).
            limit = timedelta(days=14 if _in_testing(s, i) else WAIT_DAYS)
            if started_at - anchor <= limit and not (i.outcome or {}).get("result") \
                    and (i.state != "CLOSED" or reopen_allowed(i)):
                prev = (i.run_id, i.signature, i.state)
                ticketed = _with_l2(s, i)
            break
    if prev is None:
        return None
    if signature is None:
        # The clean run proves the L1 resolution only when the user saw it and no L2 ticket took over.
        # TICKET_RESOLVED = L2's released fix is being checked: a clean run proves that fix.
        if prev[2] == "TICKET_RESOLVED":
            result = "success"
        elif ticketed or not advice_reaches_users():
            result = "clean_run"
        else:
            result = "success"
    elif prev[2] == "TICKET_RESOLVED" and signature == prev[1]:
        result = "failed"  # L2's released fix did not work for this user – always counts (DEV included)
    elif ticketed:
        return None  # another occurrence of an issue L2 already has – counted on the ticket, not an advice failure
    elif signature == prev[1]:
        if not advice_reaches_users():
            return None  # DEV / shadow mode: the user never saw the advice, so a new failure says nothing about it
        result = "failed"
    else:
        return None
    try:
        return apply_outcome({"run_id": prev[0], "result": result, "rerun_run_id": run_id, "trigger": "next log"},
                             actor="log")
    except Exception as e:  # noqa: BLE001 – the fix check is best effort
        log.warning("fix check from next log failed: %s", type(e).__name__)
        return None
