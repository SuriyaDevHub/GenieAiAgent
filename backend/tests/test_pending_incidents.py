"""One pending incident per user + task: the next run settles every older one (FR-23)."""

import json
from datetime import UTC, datetime, timedelta

from genie_ai.db import Incident, KnownIssue, session_scope
from genie_ai.intake import lifecycle, user_open
from genie_ai.intake.followup import apply_outcome
from genie_ai.intake.processor import process_run
from tests.test_lifecycle import ERR
from tests.test_triage import NULL_REF, log, rid

CLEAN = log("[INFO] : Login OK;", "[INFO] : Bot Run Completed;")


def _t(h):
    return (datetime(2026, 12, 18, 9, tzinfo=UTC) + timedelta(hours=h)).isoformat()


def _guard(bot, task, user, h, data=ERR, parent=None):
    meta = {"bot": bot, "task": task, "user_id": user, "started_at": _t(h)}
    if parent:
        meta["parent_run_id"] = parent
    return process_run(rid(), meta, data, origin="guard")


def _get(i):
    with session_scope() as s:
        x = s.get(Incident, i)
        return x.state, x.closed_reason, (x.outcome or {}).get("result")


def test_a_new_failure_settles_older_pending_incidents_of_the_same_task_only():
    a = _guard("PEND1", "Task A", "90000101", 0)
    other = _guard("PEND1", "Task B", "90000101", 1)  # another task: never touched
    b = _guard("PEND1", "Task A", "90000101", 2, NULL_REF)  # the task ran again with a different error
    st, reason, res = _get(a.id)
    assert st == "CLOSED" and res == "superseded" and reason.startswith(lifecycle.SUPERSEDED) and f"#{b.id}" in reason
    assert _get(other.id)[0] == "DIAGNOSED" and _get(b.id)[0] == "DIAGNOSED"
    # a late outcome for the superseded run changes nothing and never counts as proof
    apply_outcome({"run_id": a.run_id, "result": "success"})
    assert _get(a.id)[2] == "superseded"


def test_the_parent_genieguard_reports_on_is_kept_for_its_outcome():
    a = _guard("PEND2", "Task A", "90000102", 0)
    b = _guard("PEND2", "Task A", "90000102", 1)
    c = _guard("PEND2", "Task A", "90000102", 2, parent=b.run_id)  # GenieGuard: c is the rerun of b
    assert _get(a.id)[2] == "superseded"
    assert _get(b.id)[0] == "FIX_FAILED" and _get(c.id)[0] == "DIAGNOSED"


def test_a_clean_rerun_settles_all_older_ones():
    a = _guard("PEND3", "Task A", "90000103", 0)
    b = _guard("PEND3", "Task A", "90000103", 1, NULL_REF)
    assert _get(a.id)[2] == "superseded"
    apply_outcome({"run_id": b.run_id, "result": "clean_run"})
    assert _get(b.id)[0] == "CLOSED"


def test_incidents_on_an_open_ticket_are_left_to_the_ticket():
    a = _guard("PEND4", "Task A", "90000104", 0)
    with session_scope() as s:
        ki = KnownIssue(bot="PEND4", title="t", match_kind="error", match_key="pend4", status="confirmed",
                        jira_key="GIAT-901")
        s.add(ki)
        s.flush()
        s.get(Incident, a.id).known_issue_id = ki.id
    _guard("PEND4", "Task A", "90000104", 1, NULL_REF)
    assert _get(a.id)[0] == "DIAGNOSED" and _get(a.id)[2] is None


def test_startup_repair_keeps_only_the_latest_pending_incident():
    a = _guard("PEND5", "Task A", "90000105", 0)
    b = _guard("PEND5", "Task A", "90000105", 1)
    with session_scope() as s:  # as before Dec 2026: both left waiting
        for i in (a.id, b.id):
            x = s.get(Incident, i)
            x.state, x.closed_reason, x.outcome = "AWAITING_RERUN", "", {}
    assert lifecycle.repair_stale_pending() >= 1
    assert _get(a.id)[2] == "superseded" and _get(b.id)[0] == "AWAITING_RERUN"


class _Store:
    def __init__(self):
        self.files = {}

    def put(self, key, data, content_type="application/json"):
        self.files[key] = data


def test_open_json_lists_the_latest_open_incident_per_task_and_empties_when_settled():
    _guard("PEND6", "Task A", "90000106", 0)
    b = _guard("PEND6", "Task A", "90000106", 1, NULL_REF)
    store = _Store()
    user_open.publish(store)
    doc = json.loads(store.files[user_open.key_for("90000106")])
    rows = [t for t in doc["tasks"] if t["bot"] == "PEND6"]
    assert len(rows) == 1 and rows[0]["incident"] == b.id and rows[0]["phase"] == "waiting_rerun"
    assert "count as your rerun" in rows[0]["message"] and "user" not in json.dumps(rows[0]).replace("user_id", "")
    store.files.clear()
    user_open.publish(store)
    assert user_open.key_for("90000106") not in store.files  # unchanged: not written again
    apply_outcome({"run_id": b.run_id, "result": "clean_run"})
    user_open.publish(store)
    assert json.loads(store.files[user_open.key_for("90000106")])["tasks"] == []
