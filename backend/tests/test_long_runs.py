"""Long runs: busy-but-silent bots are tracked, not diagnosed; a later failure uses the same record."""

import json
from datetime import timedelta

from sqlalchemy import select

from genie_ai import long_runs
from genie_ai.config import get_settings
from genie_ai.connectors.storage import get_store
from genie_ai.db import Incident, LongRun, Notification, session_scope, utcnow
from genie_ai.intake.poller import poller
from genie_ai.intake.processor import process_run, publish_dependencies
from tests.test_triage import SAMPLE, rid


def _watch(run_id, **kw):
    doc = {"schema": 1, "run_id": run_id, "bot": "BOT_LR", "task": "Large file", "user_id": "4529011",
           "machine": "PC-1", "mode": "attended", "started_at": "2026-12-22T10:00:00+05:30", "phase": "long_run",
           "minutes_running": 20, "silent_minutes": 16, "busy": True, "cpu_seconds_recent": 240, "lines": 12,
           "last_step": "Creating ICON record for ISIN=XS0000000001", "processes": ["IM.exe", "EXCEL.EXE"]}
    doc.update(kw)
    get_store(get_settings()).put(f"incidents/watch/{run_id}.json", json.dumps(doc).encode())


def _lr(run_id) -> LongRun:
    with session_scope() as s:
        x = s.scalar(select(LongRun).where(LongRun.run_id == run_id))
        s.expunge(x)
        return x


def test_watch_reports_track_one_record_without_an_incident():
    run = rid()
    _watch(run)
    assert poller.poll_once()["watch"]["processed"] >= 1
    lr = _lr(run)
    assert lr.state == "WATCHING" and lr.busy and len(lr.points) == 1
    assert "XS0000000001" not in lr.last_step  # masked like every log line
    _watch(run, minutes_running=45, silent_minutes=41, progress="500 / 20000")
    poller.poll_once()
    lr = _lr(run)
    assert len(lr.points) == 2 and lr.minutes_running == 45 and lr.progress == "500 / 20000"
    assert poller.poll_once()["watch"]["processed"] == 0  # the same report is read once
    with session_scope() as s:  # not an error: no incident, nothing counted as a failure
        assert s.scalar(select(Incident).where(Incident.run_id == run)) is None
    _watch(run, phase="completed", minutes_running=112)
    poller.poll_once()
    lr = _lr(run)
    assert lr.state == "FINISHED" and lr.ended_at is not None and long_runs._dur(lr.minutes_running) == "1 h 52 min"


def test_failure_after_a_long_run_uses_the_same_run_and_keeps_the_history():
    run = rid()
    _watch(run)
    poller.poll_once()
    inc = process_run(run, {"bot": "BOT_LR", "task": "Large file", "user_id": "4529011", "failure_type": "ERROR_EXIT"},
                      SAMPLE)
    lr = _lr(run)
    assert lr.state == "FAILED" and lr.incident_id == inc.id
    _watch(run, minutes_running=60)  # a late report after the failure changes nothing
    poller.poll_once()
    assert _lr(run).state == "FAILED"


def test_hard_limit_quiet_and_lost_send_one_team_email_each():
    run = rid()
    _watch(run, minutes_running=200)  # past the 3 h default limit
    poller.poll_once()
    _watch(run, minutes_running=210, busy=False, phase="quiet")
    poller.poll_once()
    _watch(run, minutes_running=215, busy=False, phase="quiet")
    poller.poll_once()
    lr = _lr(run)
    assert lr.state == "QUIET" and set(lr.alerts) == {"limit", "quiet"}
    with session_scope() as s:  # make it stale → lost contact
        x = s.scalar(select(LongRun).where(LongRun.run_id == run))
        x.last_seen = utcnow() - timedelta(hours=2)
    assert long_runs.check()["lost"] >= 1 and _lr(run).state == "LOST"
    long_runs.check()
    with session_scope() as s:
        mails = [n for n in s.scalars(select(Notification).where(Notification.ref == f"LR-{lr.id}"))]
        assert sorted(n.kind for n in mails) == ["long_run_limit", "long_run_lost", "long_run_quiet"]
        assert all("4529011" not in (n.subject + n.body_html) for n in mails)  # team e-mails: no user IDs


def test_limits_per_task_are_published_for_genieguard():
    long_runs.set_limits({"default": {"long_after_min": 20}, "tasks": {"BOT_LR|Large file": {"hard_limit_min": 300}}},
                         "tester")
    assert long_runs.limits_for("BOT_LR", "Large file")["hard_limit_min"] == 300
    assert long_runs.limits_for("BOT_LR", "Other")["hard_limit_min"] == 180
    doc = publish_dependencies()
    assert doc["long_run"]["default"]["long_after_min"] == 20
    assert doc["long_run"]["tasks"]["BOT_LR|Large file"] == {"hard_limit_min": 300}
    long_runs.set_limits({"default": dict(long_runs.DEFAULTS), "tasks": {}}, "tester")
