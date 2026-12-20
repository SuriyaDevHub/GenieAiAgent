"""Incident lifecycle: an L2 decision waits for the rerun; the rerun (or its absence) settles the incident."""

from datetime import timedelta

from fastapi.testclient import TestClient

from genie_ai.db import Incident, VerifiedAnswer, session_scope, utcnow
from genie_ai.intake import lifecycle
from genie_ai.intake.followup import apply_outcome
from genie_ai.intake.processor import process_run
from tests.test_triage import log, rid

ERR = log("[INFO] : Writing workbook;",
          "[ERROR] : Genie.Common.AllocationException: Allocation could not be written to the workbook;",
          "   at Microsoft.Office.Interop.Excel.Range.PasteSpecial();")
ANSWER = {"category": "ENVIRONMENT", "title": "Excel issue", "message": "Close all Excel files and rerun.",
          "user_steps": ["Close Excel", "Rerun the bot"], "rerun_safe": False, "technical_summary": ""}


def _inc(bot="LC", task="Asset Addition", user="90000001", started=""):
    return process_run(rid(), {"bot": bot, "task": task, "user_id": user, "started_at": started}, ERR,
                       origin="log_fallback")


def _state(inc_id):
    with session_scope() as s:
        return s.get(Incident, inc_id).state


def test_decision_waits_for_rerun_and_success_proves_the_answer():
    from genie_ai.api.main import create_app

    inc = _inc(bot="LC1")
    with TestClient(create_app()) as c:
        bad = c.post(f"/api/v1/incidents/{inc.id}/decide", json={"decision": "wrong"})
        assert bad.status_code == 400  # wrong needs the correct category
        ok = c.post(f"/api/v1/incidents/{inc.id}/decide", json={"decision": "reuse", "answer": ANSWER})
        assert ok.status_code == 200 and ok.json()["state"] == "AWAITING_RERUN"
        d = c.get(f"/api/v1/incidents/{inc.id}").json()
        assert d["review"]["verdict"] == "correct" and d["verified_answer"]["proven"] == 0
        lst = c.get("/api/v1/incidents?status=waiting&bot=LC1").json()
        assert lst["total"] == 1 and lst["counts"]["waiting"] == 1 and lst["counts"]["open"] == 0
    apply_outcome({"run_id": inc.run_id, "result": "success", "trigger": "test"})
    assert _state(inc.id) == "RESOLVED"
    with session_scope() as s:
        assert s.get(VerifiedAnswer, inc.signature).proven_count == 1


def test_closed_too_early_reopens_when_the_rerun_fails():
    inc = _inc(bot="LC2")
    lifecycle.decide(inc.id, "l2", "once")
    with session_scope() as s:
        i = s.get(Incident, inc.id)
        i.state, i.closed_reason, i.closed_at = "CLOSED", "looks fine", utcnow()
    apply_outcome({"run_id": inc.run_id, "result": "failed", "trigger": "test"})
    assert _state(inc.id) == "FIX_FAILED"


def test_no_rerun_closes_after_two_days_and_stays_closed():
    inc = _inc(bot="LC3")
    lifecycle.decide(inc.id, "l2", "once")
    assert lifecycle.expire_waiting() == 0 or _state(inc.id) == "AWAITING_RERUN"
    lifecycle.expire_waiting(utcnow() + timedelta(days=3))
    with session_scope() as s:
        i = s.get(Incident, inc.id)
        assert i.state == "CLOSED" and i.closed_reason == lifecycle.NO_RERUN
    apply_outcome({"run_id": inc.run_id, "result": "failed", "trigger": "test"})
    assert _state(inc.id) == "CLOSED"


def test_next_log_of_same_user_and_task_is_the_rerun(monkeypatch):
    monkeypatch.setattr(lifecycle, "advice_reaches_users", lambda: True)  # live in UAT / PROD
    t0 = utcnow().replace(microsecond=0)
    first = _inc(bot="LC4", started=t0.isoformat())
    lifecycle.decide(first.id, "l2", "once")
    # another user's clean log does not count
    assert lifecycle.settle_from_next_log("LC4", "Asset Addition", "90000009", rid(), t0 + timedelta(hours=1), None) is None
    # same user, same task, an hour later, no error → the advice worked
    assert lifecycle.settle_from_next_log("LC4", "Asset Addition", "90000001", rid(), t0 + timedelta(hours=1), None) == first.id
    assert _state(first.id) == "RESOLVED"

    second = _inc(bot="LC4", started=(t0 + timedelta(hours=2)).isoformat())
    third = _inc(bot="LC4", started=(t0 + timedelta(hours=3)).isoformat())  # same error again
    lifecycle.settle_from_next_log("LC4", "Asset Addition", "90000001", third.run_id, t0 + timedelta(hours=3),
                                   third.signature)
    assert _state(second.id) == "FIX_FAILED"


def test_run_time_from_the_log_file_name():
    t = lifecycle.run_time("", "BOT_LOG/IM/Task/2026/November/90000001_Log_16Nov2026 11.29.13_PM.txt")
    assert t is not None and (t.day, t.hour, t.minute) == (16, 23, 29)


def test_old_logs_loaded_later_are_not_reruns(monkeypatch):
    """Both runs happened before the diagnosis (logs loaded into a new database): no 'Rerun failed' – in pilot/PROD.
    DEV and UAT order test logs by their file time instead (testers load them after the fact)."""
    from genie_ai.config import get_settings

    monkeypatch.setattr(lifecycle, "advice_reaches_users", lambda: True)
    monkeypatch.setattr(get_settings(), "env", "prod")
    t0 = utcnow().replace(microsecond=0) - timedelta(days=1)
    first = _inc(bot="LC5", started=t0.isoformat())
    second = _inc(bot="LC5", started=(t0 + timedelta(hours=1)).isoformat())
    assert lifecycle.settle_from_next_log("LC5", "Asset Addition", "90000001", second.run_id, t0 + timedelta(hours=1),
                                          second.signature) is None
    assert _state(first.id) == "DIAGNOSED"


def test_dev_or_shadow_never_marks_the_advice_failed():
    t0 = utcnow().replace(microsecond=0)
    first = _inc(bot="LC6", started=t0.isoformat())
    later = _inc(bot="LC6", started=(t0 + timedelta(hours=1)).isoformat())
    assert not lifecycle.advice_reaches_users()  # tests run as DEV
    assert lifecycle.settle_from_next_log("LC6", "Asset Addition", "90000001", later.run_id, t0 + timedelta(hours=1),
                                          later.signature) is None
    assert _state(first.id) == "DIAGNOSED"


def test_startup_repair_undoes_false_rerun_failed():
    t0 = utcnow().replace(microsecond=0) - timedelta(days=1)
    first = _inc(bot="LC7", started=t0.isoformat())
    second = _inc(bot="LC7", started=(t0 + timedelta(hours=1)).isoformat())
    apply_outcome({"run_id": first.run_id, "result": "failed", "rerun_run_id": second.run_id, "trigger": "next log"},
                  actor="log")  # what the old code did
    assert _state(first.id) == "FIX_FAILED"
    assert lifecycle.repair_false_fix_failed() >= 1
    assert _state(first.id) == "DIAGNOSED"


def _outcome(inc_id):
    with session_scope() as s:
        i = s.get(Incident, inc_id)
        return i.state, (i.outcome or {}).get("result"), i.closed_reason


def test_dev_clean_run_is_not_proof_that_the_advice_worked():
    t0 = utcnow().replace(microsecond=0)
    first = _inc(bot="LC8", started=t0.isoformat())
    assert lifecycle.settle_from_next_log("LC8", "Asset Addition", "90000001", rid(), t0 + timedelta(hours=1),
                                          None) == first.id
    state, result, reason = _outcome(first.id)
    assert (state, result, reason) == ("CLOSED", "clean_run", lifecycle.CLEAN_RUN)


def test_live_clean_run_proves_the_advice(monkeypatch):
    monkeypatch.setattr(lifecycle, "advice_reaches_users", lambda: True)
    t0 = utcnow().replace(microsecond=0)
    first = _inc(bot="LC9", started=t0.isoformat())
    lifecycle.settle_from_next_log("LC9", "Asset Addition", "90000001", rid(), t0 + timedelta(hours=1), None)
    assert _outcome(first.id)[:2] == ("RESOLVED", "success")


def test_clean_run_after_an_l2_ticket_is_not_advice_success(monkeypatch):
    from genie_ai.db import TicketRequest

    monkeypatch.setattr(lifecycle, "advice_reaches_users", lambda: True)
    t0 = utcnow().replace(microsecond=0)
    first = _inc(bot="LC10", started=t0.isoformat())
    with session_scope() as s:
        s.add(TicketRequest(incident_id=first.id, run_id=first.run_id, source="test", jira_key="GEN-777",
                            status="raised"))
    lifecycle.settle_from_next_log("LC10", "Asset Addition", "90000001", rid(), t0 + timedelta(hours=1), None)
    state, result, _ = _outcome(first.id)
    # the ticket stays open; this user is recovered (worked on rerun, no fix released) – never advice proof
    assert result == "clean_run" and state == "RESOLVED" and _outcome(first.id)[2] == lifecycle.RECOVERED
    with session_scope() as s:
        for tr in s.query(TicketRequest).filter(TicketRequest.jira_key == "GEN-777"):
            s.delete(tr)


def test_startup_repair_undoes_false_advice_worked():
    t0 = utcnow().replace(microsecond=0)
    first = _inc(bot="LC11", started=t0.isoformat())
    apply_outcome({"run_id": first.run_id, "result": "success", "rerun_run_id": rid(), "trigger": "next log"},
                  actor="log")  # what the old code did in DEV
    assert _state(first.id) == "RESOLVED"
    assert lifecycle.repair_false_success() >= 1
    assert _outcome(first.id) == ("CLOSED", "clean_run", lifecycle.CLEAN_RUN)
