"""What happens after the answer: fix verification (outcome files) and ticket submissions (TECHNICAL_WORKFLOW §16).

* incidents/outcome/<failed run_id>.json   – GenieGuard: the rerun after our advice succeeded or failed
* incidents/submitted/<run_id>.json        – GenieGuard: the user reviewed the pre-filled ticket and submitted it
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import select

from genie_ai.config import get_settings
from genie_ai.contracts import ObjectStore
from genie_ai.db import Incident, Run, TicketRequest, audit, session_scope, utcnow
from genie_ai.intake.processor import IntakeError, validate_run_id
from genie_ai.masking.masker import get_masker

log = logging.getLogger(__name__)
MAX_DOC_BYTES = 64 * 1024
OUTCOME_RESULTS = {"success", "failed", "not_rerun", "clean_run"}


def apply_outcome(doc: dict, actor: str = "guard") -> int | None:
    """Fix verification. Returns the incident id, or None when the run is unknown."""
    inc_id = _apply_outcome(doc, actor)
    if inc_id is not None and str(doc.get("result")) in ("success", "clean_run"):
        _supersede_before(inc_id)
    if inc_id is not None:
        from genie_ai import known_issues

        try:  # every affected user reran OK → tell L2 once (known issue)
            known_issues.check_reruns_for_incident(inc_id)
        except Exception as e:  # noqa: BLE001 – the fix check itself is already saved
            log.warning("known issue rerun check failed: %s", type(e).__name__)
    return inc_id


def _supersede_before(inc_id: int) -> None:
    """GenieGuard says the rerun worked: older pending incidents of the same user + task are settled too."""
    from genie_ai.intake import lifecycle

    with session_scope() as s:
        row = s.execute(select(Incident, Run).join(Run, Run.run_id == Incident.run_id)
                        .where(Incident.id == inc_id)).first()
        if row is None:
            return
        inc, run = row
        args = (inc.bot, inc.task or "", run.user_id or "", run.run_id, run.started_at, run.source_key or "")
    try:
        lifecycle.supersede_older(*args, why="a later run of the task worked")
    except Exception as e:  # noqa: BLE001 – best effort
        log.warning("supersede failed: %s", type(e).__name__)


def _apply_outcome(doc: dict, actor: str = "guard") -> int | None:
    run_id = validate_run_id(str(doc.get("run_id", "")))
    result = str(doc.get("result", ""))
    if result not in OUTCOME_RESULTS:
        raise IntakeError("unknown outcome result")
    rerun = doc.get("rerun_run_id")
    if rerun:
        validate_run_id(str(rerun))
    with session_scope() as s:
        inc = s.scalar(select(Incident).where(Incident.run_id == run_id))
        if inc is None:
            return None
        if (inc.outcome or {}).get("result") == "superseded":
            return inc.id  # already settled by a later run of the same task
        inc.outcome = {"result": result, "rerun_run_id": rerun, "trigger": str(doc.get("trigger", ""))[:30],
                       "exit_code": doc.get("exit_code"), "at": utcnow().isoformat(),
                       **({"test": True} if doc.get("test") else {})}
        from genie_ai.intake import lifecycle

        if result in ("success", "clean_run") and inc.state != "TICKET_RESOLVED" and lifecycle._with_l2(s, inc):
            # ran OK while L2's ticket is still open and no fix was released: the user is recovered – the ticket
            # stays open (Users Affected marks the user "recovered"); never proof of an answer
            inc.outcome = {**inc.outcome, "recovered": True}
            inc.state, inc.closed_reason, inc.closed_at = "RESOLVED", lifecycle.RECOVERED, utcnow()
            audit(s, actor, "incident.recovered", "incident", inc.id, result=result, trigger=inc.outcome["trigger"])
            return inc.id
        if result == "clean_run":  # the task ran cleanly, but it proves nothing about the advice
            if inc.state in ("DIAGNOSED", "AWAITING_RERUN") and not lifecycle._with_l2(s, inc):
                inc.state, inc.closed_reason, inc.closed_at = "CLOSED", lifecycle.CLEAN_RUN, utcnow()
            audit(s, actor, "incident.outcome", "incident", inc.id, result=result, trigger=inc.outcome["trigger"])
            return inc.id
        if inc.state not in ("TICKET_REQUESTED", "TICKET_RAISED", "CLOSED"):
            inc.state = {"success": "RESOLVED", "failed": "FIX_FAILED"}.get(result, inc.state)
        elif result == "failed" and lifecycle.reopen_allowed(inc):  # closed by hand too early: the advice did not work
            inc.state, inc.closed_reason, inc.closed_at = "FIX_FAILED", "", None
        if doc.get("test") or (inc.evidence or {}).get("simulated"):  # a tester's rerun log, or the GenieGuard
            # simulator: never counts towards answers or AI suggestions
            audit(s, actor, "incident.outcome", "incident", inc.id, result=result, trigger=inc.outcome["trigger"])
            return inc.id
        lifecycle.track_answer(s, inc, result)
        if result == "success":
            from genie_ai import learning

            try:
                with s.begin_nested():
                    learning.suggest_from_success(s, inc)
            except Exception as e:  # noqa: BLE001 – learning must never block the fix check
                log.warning("AI suggestion failed: %s", type(e).__name__)
            if inc.source == "kb":
                from genie_ai.kb import articles

                try:
                    with s.begin_nested():
                        articles.record_proof(s, (inc.decision or {}).get("kb_key") or "", inc.id)
                except Exception as e:  # noqa: BLE001 – same: never blocks the fix check
                    log.warning("KB proof not recorded: %s", type(e).__name__)
        audit(s, actor, "incident.outcome", "incident", inc.id, result=result, trigger=inc.outcome["trigger"])
        return inc.id


def mark_parent_failed(parent_run_id: str) -> None:
    """A new failure that names a parent run = the advice for the parent did not fix it."""
    with session_scope() as s:
        inc = s.scalar(select(Incident).where(Incident.run_id == parent_run_id))
        from genie_ai.intake import lifecycle

        if inc is not None and (inc.state in ("DIAGNOSED", "AWAITING_RERUN") or lifecycle.reopen_allowed(inc)):
            inc.state, inc.closed_reason, inc.closed_at = "FIX_FAILED", "", None
            if not (inc.evidence or {}).get("simulated"):
                lifecycle.track_answer(s, inc, "failed")


def create_ticket_request(run_id: str, *, source: str, user_id: str = "", comments: str = "",
                          urgency: str = "normal", actor: str = "guard") -> int | None:
    validate_run_id(run_id)
    with session_scope() as s:
        inc = s.scalar(select(Incident).where(Incident.run_id == run_id))
        if inc is None:
            return None
        existing = s.scalar(select(TicketRequest).where(TicketRequest.incident_id == inc.id))
        if existing:
            return existing.id
        comments = comments[:2000]
        tr = TicketRequest(incident_id=inc.id, run_id=run_id, source=source, user_id=user_id[:100],
                           urgency="urgent" if urgency == "urgent" else "normal", comments_raw=comments,
                           comments_masked=get_masker().mask(comments).text if comments else "")
        s.add(tr)
        if inc.state not in ("TICKET_RAISED", "CLOSED"):
            inc.state = "TICKET_REQUESTED"
        s.flush()
        audit(s, actor, "ticket.requested", "incident", inc.id, source=source, urgency=tr.urgency)
        tr_id, inc_id = tr.id, inc.id
        from genie_ai import access_requests

        access, already = access_requests.is_access(inc), ""
        if access:  # missing access: its own request to the Genie team – never a bot ticket or a known issue
            already = access_requests.on_request(s, tr, inc)
            audit(s, actor, "access.requested", "incident", inc.id, already=bool(already))
    if access:
        from genie_ai.intake.processor import update_status_for_access

        try:
            update_status_for_access(inc_id, already, already=bool(already))
        except Exception:  # noqa: BLE001
            log.warning("GenieGuard status not updated for access request %s", tr_id)
        return tr_id
    with session_scope() as s:
        inc = s.get(Incident, inc_id)
        tr = s.get(TicketRequest, tr_id)
        di_id = _open_outage(s, inc)
        if di_id:  # a system is down: one alert for everyone already went to the team – never one ticket per run
            tr.status, tr.handled_by = "handled", "outage"
            tr.note = f"No ticket – outage #{di_id} is open; the user is emailed when the system is back."
            if inc.state == "TICKET_REQUESTED":
                inc.state = "DIAGNOSED"
    if di_id:
        from genie_ai.intake.processor import update_status_for_outage

        try:
            update_status_for_outage(di_id, asked=inc_id)
        except Exception:  # noqa: BLE001
            log.warning("GenieGuard status not updated for outage %s", di_id)
        return tr_id
    # Known issues: a request for a confirmed issue adds the user to its ticket; otherwise it proposes the issue to L2.
    from genie_ai import known_issues
    from genie_ai.db import KnownIssue

    fix_phase, fix_ki = "", 0
    try:
        known_issues.after_incident(inc_id, force=True, actor=actor)
        with session_scope() as s:
            inc = s.get(Incident, inc_id)
            ki = s.get(KnownIssue, inc.known_issue_id) if inc.known_issue_id else None
            tr = s.get(TicketRequest, tr_id)
            linked = bool(ki and ki.status == "confirmed" and ki.jira_key)
            key = ki.jira_key if linked else ""
            no_ticket_yet = bool(ki is not None and not ki.jira_key)
            from genie_ai.ki_testing import TESTING

            fix_phase = ("testing" if ki.status in TESTING else "done") if (
                ki is not None and ki.jira_key and ki.status in (*TESTING, "fix_released")) else ""
            if fix_phase and tr.status == "pending":  # gap A: the fix is already out – nothing to add, run it again
                tr.status, tr.jira_key, tr.handled_by = "handled", ki.jira_key, "fix-ready"
                tr.note = "A fix is ready – the user was asked to run the task again instead of being added."
                fix_ki = ki.id
            if linked and tr.status == "pending":
                tr.status, tr.jira_key, tr.handled_by = "linked", ki.jira_key, "known-issue"
                inc.state = "TICKET_RAISED"
        if fix_phase:
            from genie_ai.intake.processor import update_status_for_known_issue

            update_status_for_known_issue(fix_ki, fix_phase)
            return tr_id
        if linked:
            from genie_ai.notify import events

            events.ticket_raised(tr_id, linked=True)
            _after_link(inc_id, key)
        elif no_ticket_yet:  # the issue's first ticket is being raised: tell the others now
            from genie_ai.intake.processor import update_status_for_request

            update_status_for_request(inc_id)
    except Exception:  # noqa: BLE001 – the request itself is stored; L2 handles it from the Review queue
        pass
    return tr_id


def _open_outage(s, inc: Incident) -> int | None:
    """The open (declared or detected) outage this incident belongs to, if any."""
    from genie_ai.db import DependencyIncident

    if not inc.dependency_incident_id:
        return None
    di = s.get(DependencyIncident, inc.dependency_incident_id)
    return di.id if di is not None and di.state in ("OPEN", "SUSPECTED") else None


def _after_link(inc_id: int, key: str) -> None:
    """The user was added to an open ticket: their GenieGuard says so (FR-21) and Users Affected is updated now."""
    from genie_ai.db import JiraTicket
    from genie_ai.intake.processor import update_status_for_ticket
    from genie_ai.integrations.jira import refresh_descriptions

    try:
        update_status_for_ticket(inc_id, key, linked=True)
    except Exception:  # noqa: BLE001
        log.warning("GenieGuard status not updated for %s", key)
    with session_scope() as s:
        jt = s.get(JiraTicket, key)
        if jt is not None:
            jt.desc_dirty = True
    if get_settings().jira_enabled:
        try:
            refresh_descriptions(force_key=key)
        except Exception:  # noqa: BLE001 – the regular refresh retries
            log.warning("Users Affected refresh for %s failed", key)


def poll_outcomes(store: ObjectStore, seen, mark) -> dict:
    settings = get_settings()
    done = failed = 0
    for obj in store.list("incidents/outcome/"):
        if not obj.key.endswith(".json") or seen(obj.key, obj.etag, settings.intake_max_attempts):
            continue
        try:
            doc = json.loads(store.get(obj.key, MAX_DOC_BYTES))
            if not isinstance(doc, dict):
                raise IntakeError("outcome is not an object")
            if doc.get("run_id") != obj.key.rsplit("/", 1)[-1][:-5]:
                raise IntakeError("outcome run_id does not match the file name")
            inc_id = apply_outcome(doc)
            mark(obj.key, "outcome", "done" if inc_id else "skipped", obj.etag, doc["run_id"])
            done += 1
        except Exception as e:  # noqa: BLE001
            mark(obj.key, "outcome", "failed", obj.etag, "", f"{type(e).__name__}: {e}")
            failed += 1
    return {"processed": done, "failed": failed}


def poll_submissions(store: ObjectStore, seen, mark) -> dict:
    settings = get_settings()
    done = failed = 0
    for obj in store.list("incidents/submitted/"):
        if not obj.key.endswith(".json") or seen(obj.key, obj.etag, settings.intake_max_attempts):
            continue
        run_id = obj.key.rsplit("/", 1)[-1][:-5]
        try:
            doc = json.loads(store.get(obj.key, MAX_DOC_BYTES))
            if not isinstance(doc, dict) or doc.get("run_id") != run_id:
                raise IntakeError("submission does not match the file name")
            tr = create_ticket_request(run_id, source="user", user_id=str(doc.get("user_id", "")),
                                       comments=str(doc.get("comments", "")), urgency=str(doc.get("urgency", "")))
            if tr is None:
                raise IntakeError("unknown run – incident not processed yet")  # retried next poll
            mark(obj.key, "submitted", "done", obj.etag, run_id)
            done += 1
        except Exception as e:  # noqa: BLE001
            mark(obj.key, "submitted", "failed", obj.etag, run_id, f"{type(e).__name__}: {e}")
            failed += 1
    return {"processed": done, "failed": failed}
