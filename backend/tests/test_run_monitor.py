"""Run monitor: every run GenieGuard reports – start, while running, end – live, per bot, per user, history."""

from genie_ai import long_runs, run_monitor
from genie_ai.auth import allowed
from genie_ai.db import LongRun, session_scope
from tests.test_triage import rid


def _doc(run: str, phase: str, minutes: float = 0.0, **kw) -> dict:
    return {"schema": 1, "run_id": run, "bot": "MON", "task": "Daily load", "user_id": "4529301", "machine": "PC-1",
            "mode": "attended", "phase": phase, "minutes_running": minutes, "silent_minutes": 0, "busy": True,
            "lines": 5, "last_step": "Saving to ICON", **kw}


def _state(run: str) -> tuple[str, str, bool]:
    with session_scope() as s:
        lr = s.query(LongRun).filter_by(run_id=run).one()
        return lr.state, lr.result, bool(lr.is_long)


def test_every_run_is_recorded_from_start_to_end():
    ok, bad, partial = rid(), rid(), rid()
    long_runs.ingest(ok, _doc(ok, "started"))
    assert _state(ok) == ("RUNNING", "", False)
    assert any(r["run_id"] == ok for r in run_monitor.live(True)["items"])
    long_runs.ingest(ok, _doc(ok, "running", 5))
    long_runs.ingest(ok, _doc(ok, "completed", 6))
    assert _state(ok) == ("FINISHED", "completed", False)  # a normal run: not a long run, no e-mail
    long_runs.ingest(bad, _doc(bad, "started"))
    long_runs.ingest(bad, _doc(bad, "hung", 31))
    assert _state(bad)[:2] == ("FAILED", "hung")
    long_runs.ingest(partial, _doc(partial, "partial", 2))
    assert _state(partial) == ("FINISHED", "partial", False)
    assert not any(r["run_id"] == ok for r in run_monitor.live(True)["items"])


def test_a_run_past_the_limit_becomes_a_long_run():
    run = rid()
    long_runs.ingest(run, _doc(run, "started"))
    long_runs.ingest(run, _doc(run, "running", 20))  # default long-run limit: 15 min
    assert _state(run) == ("WATCHING", "", True)
    ids = [r["run_id"] for r in long_runs_list()]
    assert run in ids


def long_runs_list():
    from fastapi.testclient import TestClient

    from genie_ai.api.main import create_app

    return TestClient(create_app()).get("/api/v1/long-runs?state=all").json()["items"]


def test_bots_and_users_reports_and_who_sees_user_ids():
    run = rid()
    long_runs.ingest(run, _doc(run, "completed", 3))
    rep = run_monitor.bots(7, show_user=False)
    mon = next(b for b in rep["items"] if b["bot"] == "MON")
    task = mon["tasks"][0]
    assert task["runs"] >= 1 and task["completed"] >= 1 and task["users"] == []  # viewers: counts only
    l2 = next(b for b in run_monitor.bots(7, show_user=True)["items"] if b["bot"] == "MON")
    assert any(u["user_id"] == "4529301" for u in l2["tasks"][0]["users"])
    assert any(u["user_id"] == "4529301" for u in run_monitor.users(7)["items"])
    hidden = run_monitor.history("", "", 7, 50, show_user=False)["items"]
    assert all(r["user_id"] in ("hidden", "") for r in hidden)
    assert allowed("viewer", "GET", "/monitor/bots") and not allowed("viewer", "GET", "/monitor/live")
    assert allowed("admin", "GET", "/monitor/live") and allowed("admin", "GET", f"/monitor/runs/{run}")
