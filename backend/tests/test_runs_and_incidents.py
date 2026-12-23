"""Live monitoring + incidents together: one user with two tasks at once, several users with the same problem,
reruns counted against the right task, and every run record pointing at its incident."""

import json

from sqlalchemy import select

from genie_ai import run_monitor
from genie_ai.config import get_settings
from genie_ai.connectors.storage import get_store
from genie_ai.db import Incident, LongRun, session_scope
from genie_ai.intake import user_open
from genie_ai.intake.poller import poller
from tests.test_known_issues import DEFECT, LOCKED
from tests.test_triage import rid

BOT = "XRUN"


def _put(key: str, doc) -> None:
    get_store(get_settings()).put(key, doc if isinstance(doc, bytes) else json.dumps(doc).encode())


def _watch(run_id, user, task, phase, minutes=1.0, parent=""):
    _put(f"incidents/watch/{run_id}.json", {
        "schema": 1, "run_id": run_id, "bot": BOT, "task": task, "user_id": user, "machine": "PC-1", "mode": "attended",
        "started_at": "2026-12-23T10:00:00+05:30", "phase": phase, "minutes_running": minutes, "silent_minutes": 0,
        "busy": True, "lines": 5, "last_step": "Saving", "parent_run_id": parent})


def _fail(run_id, user, task, data, failure="ERROR_EXIT", parent=""):
    _watch(run_id, user, task, "failed", 2, parent)
    _put(f"incidents/incoming/{run_id}/log.txt", data)
    _put(f"incidents/incoming/{run_id}/meta.json", {
        "run_id": run_id, "bot": BOT, "task": task, "user_id": user, "machine": "PC-1", "mode": "attended",
        "failure_type": failure, "exit_code": 1, "last_step": "Saving", "parent_run_id": parent,
        "started_at": "2026-12-23T10:00:00+05:30", "ended_at": "2026-12-23T10:02:00+05:30"})


def _inc(run_id) -> Incident:
    with session_scope() as s:
        i = s.scalar(select(Incident).where(Incident.run_id == run_id))
        s.expunge(i)
        return i


def _open_tasks(user) -> dict:
    with session_scope() as s:
        return {e["task"]: e for e in user_open.build(s, user)}


def test_two_tasks_at_once_then_rerun_settles_only_its_own_task():
    u = "4529301"
    a, b = rid(), rid()
    _watch(a, u, "Bond Set-up", "started")  # both running at the same time on one PC
    _watch(b, u, "Price Upload", "started")
    poller.poll_once()
    live = {r["run_id"]: r for r in run_monitor.live(True)["items"]}
    assert live[a]["state"] == live[b]["state"] == "RUNNING"

    _fail(a, u, "Bond Set-up", DEFECT)
    _fail(b, u, "Price Upload", LOCKED)
    poller.poll_once()
    ia, ib = _inc(a), _inc(b)
    assert ia.id != ib.id and ia.task == "Bond Set-up" and ib.task == "Price Upload"
    with session_scope() as s:  # each run record points at its own incident
        rec = {x.run_id: x for x in s.scalars(select(LongRun).where(LongRun.run_id.in_((a, b))))}
        assert rec[a].incident_id == ia.id and rec[b].incident_id == ib.id
        assert rec[a].state == rec[b].state == "FAILED"
    assert set(_open_tasks(u)) == {"Bond Set-up", "Price Upload"}  # GenieGuard shows one notice per task

    # the user reruns ONE task; while it runs, L2 sees it is the rerun of that task's incident
    r = rid()
    _watch(r, u, "Price Upload", "running", parent=b)
    poller.poll_once()
    row = next(x for x in run_monitor.live(True)["items"] if x["run_id"] == r)
    assert row["rerun_of"] == ib.id and row["open_incident"] == ib.id
    _watch(r, u, "Price Upload", "completed", 3, parent=b)
    _put(f"incidents/outcome/{b}.json", {"run_id": b, "result": "success", "rerun_run_id": r, "trigger": "user"})
    poller.poll_once()
    assert _inc(b).state == "RESOLVED"
    assert _inc(a).state not in ("RESOLVED", "CLOSED")  # the other task's problem is untouched
    assert set(_open_tasks(u)) == {"Bond Set-up"}

    runs = run_monitor.runs_of_incident(_inc(b), True)  # the incident lists its failed run and the rerun
    assert [x["run_id"] for x in runs] == [b, r] and runs[1]["rerun_of"] == ib.id and runs[1]["result"] == "completed"


def test_same_problem_for_several_users_is_one_known_issue_but_each_user_keeps_their_own_run():
    runs = {u: rid() for u in ("4529311", "4529312")}
    for u, run in runs.items():
        _fail(run, u, "Allocation", DEFECT)
    poller.poll_once()
    incs = {u: _inc(run) for u, run in runs.items()}
    assert len({i.id for i in incs.values()}) == 2  # one incident per user's run …
    assert len({i.known_issue_id for i in incs.values()}) == 1 and None not in {i.known_issue_id for i in incs.values()}  # … one problem
    for u in runs:
        assert _open_tasks(u)["Allocation"]["incident"] == incs[u].id  # each user's notice is about their own run
    hist = run_monitor.history("", "", 7, 50, True, bot=BOT, task="Allocation")["items"]
    assert {h["user_id"] for h in hist} >= set(runs) and all(h["incident_id"] for h in hist if h["run_id"] in runs.values())
    viewer = run_monitor.history("", "", 7, 50, False, bot=BOT, task="Allocation")["items"]
    assert all(h["user_id"] in ("hidden", "") for h in viewer)  # viewers never see who


def test_overview_counts_by_lane_and_hides_users_from_viewers():
    u = "4529321"
    for task, phase in (("Lane A", "completed"), ("Lane B", "failed"), ("Lane B", "cancelled")):
        _watch(rid(), u, task, phase, 2)
    poller.poll_once()
    l2 = run_monitor.trends(7, BOT, "", u, True, "Asia/Kolkata", True)
    assert l2["timeline"]["lane_kind"] == "user" and [x["lane"] for x in l2["timeline"]["lanes"]] == [u]
    assert l2["kpi"]["cancelled"] == 1 and {f["task"] for f in l2["failing"]} == {f"{BOT} · Lane A", f"{BOT} · Lane B"}
    viewer = run_monitor.trends(7, BOT, "", u, True, "Asia/Kolkata", False)  # user filter ignored for viewers
    assert viewer["timeline"]["lane_kind"] == "bot · task" and "users" not in viewer["options"]
    assert all(not ln["lane"].isdigit() for ln in viewer["timeline"]["lanes"])


def test_rerun_that_fails_again_keeps_one_open_notice_per_task():
    u = "4529331"
    first = rid()
    _fail(first, u, "Recon", DEFECT)
    poller.poll_once()
    again = rid()
    _fail(again, u, "Recon", DEFECT, parent=first)
    _put(f"incidents/outcome/{first}.json", {"run_id": first, "result": "failed", "rerun_run_id": again, "trigger": "user"})
    poller.poll_once()
    assert _inc(first).state == "FIX_FAILED"  # the advice did not work – counted against the first failure
    notice = _open_tasks(u)["Recon"]
    assert notice["incident"] == _inc(again).id  # the user's window talks about the latest failure only
    runs = run_monitor.runs_of_incident(_inc(first), True)
    assert [x["run_id"] for x in runs] == [first, again] and runs[1]["incident_id"] == _inc(again).id
