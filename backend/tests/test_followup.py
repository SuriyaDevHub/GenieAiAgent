"""W4: fix verification, ticket submissions and the review queue."""

import json

from fastapi.testclient import TestClient

from genie_ai.config import get_settings
from genie_ai.connectors.storage import get_store
from genie_ai.db import Incident, TicketRequest, session_scope
from genie_ai.intake.poller import poller
from genie_ai.intake.processor import process_run
from tests.test_triage import NULL_REF, SAMPLE, rid


def _inc(run_id: str) -> Incident:
    with session_scope() as s:
        from sqlalchemy import select
        i = s.scalar(select(Incident).where(Incident.run_id == run_id))
        s.expunge(i)
        return i


def test_outcome_files_verify_fix_and_failed_rerun():
    store = get_store(get_settings())
    ok, bad = rid(), rid()
    process_run(ok, {"bot": "BOT_F", "user_id": "u1"}, SAMPLE)
    process_run(bad, {"bot": "BOT_F", "user_id": "u2"}, SAMPLE)
    store.put(f"incidents/outcome/{ok}.json", json.dumps(
        {"run_id": ok, "result": "success", "rerun_run_id": rid(), "trigger": "user_rerun", "exit_code": 0}).encode())
    store.put(f"incidents/outcome/{bad}.json", json.dumps(
        {"run_id": bad, "result": "failed", "rerun_run_id": rid(), "exit_code": 1}).encode())
    store.put(f"incidents/outcome/{rid()}.json", json.dumps({"run_id": "mismatch-id-0001", "result": "success"}).encode())
    res = poller.poll_once()["outcomes"]
    assert res["processed"] >= 2 and res["failed"] >= 1
    assert _inc(ok).state == "RESOLVED" and _inc(ok).outcome["result"] == "success"
    assert _inc(bad).state == "FIX_FAILED"
    assert poller.poll_once()["outcomes"]["processed"] == 0  # processed once


def test_a_rewritten_outcome_counts_not_rerun_then_the_next_run_worked():
    """The user closed the answer (not_rerun), then ran the task again later: GenieGuard rewrites the same outcome
    file with the result of that run – it must be read again, or the rerun is never counted."""
    store = get_store(get_settings())
    run = rid()
    process_run(run, {"bot": "BOT_F2", "user_id": "u3"}, SAMPLE)
    store.put(f"incidents/outcome/{run}.json", json.dumps({"run_id": run, "result": "not_rerun"}).encode())
    poller.poll_once()
    assert _inc(run).state != "RESOLVED"
    store.put(f"incidents/outcome/{run}.json", json.dumps(
        {"run_id": run, "result": "success", "rerun_run_id": rid(), "trigger": "next_run", "exit_code": 0}).encode())
    poller.poll_once()
    assert _inc(run).state == "RESOLVED" and _inc(run).outcome["result"] == "success"


def test_linked_rerun_failure_marks_parent_failed():
    parent = rid()
    process_run(parent, {"bot": "BOT_L", "user_id": "u1"}, SAMPLE)
    process_run(rid(), {"bot": "BOT_L", "user_id": "u1", "parent_run_id": parent}, SAMPLE)
    assert _inc(parent).state == "FIX_FAILED"


def test_submission_creates_masked_ticket_request_once():
    store = get_store(get_settings())
    run_id = rid()
    process_run(run_id, {"bot": "BOT_T", "user_id": "u3"}, NULL_REF)
    doc = {"run_id": run_id, "user_id": "u3", "urgency": "urgent",
           "comments": "Failed again, please call jane.doe@example.com"}
    store.put(f"incidents/submitted/{run_id}.json", json.dumps(doc).encode())
    store.put(f"incidents/submitted/{rid()}.json", json.dumps({"run_id": rid()}).encode())  # name/content mismatch
    poller.poll_once()
    inc = _inc(run_id)
    assert inc.state == "TICKET_REQUESTED"
    with session_scope() as s:
        from sqlalchemy import select
        t = s.scalar(select(TicketRequest).where(TicketRequest.run_id == run_id))
        assert t.urgency == "urgent" and t.source == "user"
        assert "jane.doe@example.com" not in t.comments_masked and "<EMAIL" in t.comments_masked


def test_unattended_unknown_failure_auto_submits_ticket():
    run_id = rid()
    process_run(run_id, {"bot": "BOT_U", "user_id": "u4", "mode": "unattended"}, NULL_REF)
    assert _inc(run_id).state == "TICKET_REQUESTED"


def test_review_queue_review_ticket_and_close_api():
    from genie_ai.api.main import create_app

    run_id = rid()
    process_run(run_id, {"bot": "BOT_Q", "user_id": "u5"}, NULL_REF)
    iid = _inc(run_id).id
    with TestClient(create_app()) as c:
        q = c.get("/api/v1/review/queue?kind=unknown").json()
        assert iid in [i["id"] for i in q["items"]] and {x["kind"] for x in q["queues"]} >= {"tickets", "ai"}
        assert c.post(f"/api/v1/intake/simulate-submission/{iid}").status_code == 200
        q = c.get("/api/v1/review/queue?kind=tickets").json()
        ki = c.get(f"/api/v1/incidents/{iid}").json().get("known_issue_id")
        if ki:  # the request made it a known issue: decided once on the known issue, not in the incident list
            assert iid not in [i["id"] for i in q["items"]] and ki in [k["id"] for k in q["known_issues"]]
        tr = c.get(f"/api/v1/incidents/{iid}").json()["ticket_request"]
        assert c.post(f"/api/v1/incidents/{iid}/review", json={"verdict": "wrong"}).status_code == 400
        assert c.post(f"/api/v1/incidents/{iid}/review",
                      json={"verdict": "wrong", "corrected_category": "DATA", "note": "empty file"}).status_code == 200
        assert iid not in [i["id"] for i in c.get("/api/v1/review/queue?kind=unknown").json()["items"]]
        assert c.post(f"/api/v1/ticket-requests/{tr['id']}", json={"status": "handled", "jira_key": "bad key"}).status_code == 422
        assert c.post(f"/api/v1/ticket-requests/{tr['id']}", json={"status": "handled", "jira_key": "GEN-42"}).status_code == 200
        d = c.get(f"/api/v1/incidents/{iid}").json()
        assert d["state"] == "TICKET_RAISED" and d["ticket_request"]["jira_key"] == "GEN-42"
        assert d["review"]["corrected_category"] == "DATA"
        assert c.post(f"/api/v1/incidents/{iid}/close", json={"reason": "duplicate"}).json()["state"] == "CLOSED"
        summary = c.get("/api/v1/usage/summary").json()
        assert summary["review"]["wrong"] >= 1 and "fix_verification" in summary
