"""Known issue "In Testing": one email per user, rerun tracking, team told to close by hand – status never changed."""

from datetime import timedelta

from sqlalchemy import func, select

from genie_ai import ki_testing, known_issues
from genie_ai.auth import allowed
from genie_ai.db import Incident, KnownIssue, Notification, session_scope, utcnow
from genie_ai.intake.followup import apply_outcome, create_ticket_request
from tests.test_known_issues import DEFECT, LOCKED, _run

DESC = "*Problem statement:* index error\n*L2 RCA:* split used a negative index\n*L2 Resolution:* Bot 2.4.2 fixed it."


def _mails(kind: str, ref: str) -> list[Notification]:
    with session_scope() as s:
        return list(s.scalars(select(Notification).where(Notification.kind == kind, Notification.ref == ref)))


def _issue(bot: str, key: str):
    a1 = _run(bot, "Task A", "t1", DEFECT)
    a2 = _run(bot, "Task A", "t1", DEFECT)  # same user, same task, twice
    b = _run(bot, "Task B", "t2", DEFECT)
    with session_scope() as s:
        ki_id = s.get(Incident, b.id).known_issue_id
    known_issues.confirm(ki_id, "l2", jira_key=key)
    for inc, user in ((a2, "t1"), (b, "t2")):  # both clicked Add me: they are on the ticket and get its e-mails
        create_ticket_request(inc.run_id, source="user", user_id=user)
    return ki_id, a1, a2, b


def _status(ki_id: int) -> str:
    with session_scope() as s:
        return s.get(KnownIssue, ki_id).status


def test_in_testing_one_mail_per_user_then_all_pass_asks_team_to_close():
    ki_id, a1, a2, b = _issue("KIT_PASS", "GIAT-901")
    assert ki_testing.on_jira_testing("GIAT-901", DESC) == [ki_id]
    assert _status(ki_id) == "in_testing"
    with session_scope() as s:
        assert {s.get(Incident, i.id).state for i in (a1, a2, b)} == {"TICKET_RESOLVED"}
        assert "Bot 2.4.2" in s.get(KnownIssue, ki_id).fix_text
    assert len(_mails("ki_testing", "GIAT-901")) == 2  # t1 had two incidents – still one email
    assert len(_mails("ki_testing_l2", "GIAT-901")) == 1
    assert ki_testing.on_jira_testing("GIAT-901", DESC, fresh=False) == []  # still In Testing: nothing new

    apply_outcome({"run_id": a2.run_id, "result": "success", "trigger": "next log"}, actor="log")
    ki_testing.tick()
    assert _status(ki_id) == "in_testing"  # t2 has not rerun yet
    with session_scope() as s:
        assert s.get(Incident, a1.id).state == "RESOLVED"  # t1's clean Task A rerun covers both incidents
    apply_outcome({"run_id": b.run_id, "result": "success", "trigger": "guard"}, actor="guard")
    ki_testing.tick()
    ki_testing.tick()
    assert _status(ki_id) == "ready_to_close"  # the service does NOT move the ticket – the team is asked
    passed = _mails("ki_testing_passed", "GIAT-901")
    assert len(passed) == 1 and "2/2" in passed[0].body_html
    assert known_issues.get(ki_id)["testing"]["clean_reruns"] == 2  # a2 + b; a1 was covered, not rerun
    t = known_issues.get(ki_id, show_users=True)["testing"]
    assert t["passed"] == 2 and t["failed"] == 0 and {r["user_id"] for r in t["rows"]} == {"t1", "t2"}

    known_issues.on_jira_done("GIAT-901", "Fixed", DESC)  # L2 closes it by hand
    assert _status(ki_id) == "resolved"
    assert _mails("known_issue_resolved", "GIAT-901") == []  # users were already asked to rerun


def test_failure_during_testing_alerts_team_and_user_and_a_new_round_starts():
    ki_id, a1, a2, b = _issue("KIT_FAIL", "GIAT-902")
    ki_testing.on_jira_testing("GIAT-902", DESC)
    other = _run("KIT_FAIL", "Task B", "t2", LOCKED)  # a different error is not a failure of the fix
    with session_scope() as s:
        assert s.get(Incident, other.id).known_issue_id != ki_id
    assert _status(ki_id) == "in_testing"

    again = _run("KIT_FAIL", "Task B", "t2", DEFECT)  # the same error after the fix
    assert _status(ki_id) == "testing_failed"
    assert again.decision["known_issue"]["testing"] and again.decision["ticket"]["action"] == "none"
    assert len(_mails("ki_testing_failed", "GIAT-902")) == 1
    assert len(_mails("ki_testing_failed_user", "GIAT-902")) == 1
    _run("KIT_FAIL", "Task B", "t2", DEFECT)  # same user fails again: no second email in this round
    ki_testing.tick()
    assert len(_mails("ki_testing_failed", "GIAT-902")) == 1
    assert ki_testing.on_jira_testing("GIAT-902", DESC, fresh=False) == []  # stays In Testing: no new round

    ki_testing.on_jira_left_testing("GIAT-902")  # L2 moves it back to rework the fix
    assert _status(ki_id) == "confirmed"
    ki_testing.on_jira_testing("GIAT-902", DESC)  # and into In Testing again: round 2
    assert _status(ki_id) == "in_testing"
    with session_scope() as s:
        assert s.get(KnownIssue, ki_id).testing["round"] == 2
    assert len(_mails("ki_testing", "GIAT-902")) == 4  # 2 users × 2 rounds


def test_reminder_then_team_notice_for_users_who_do_not_rerun():
    ki_id, a1, a2, b = _issue("KIT_WAIT", "GIAT-903")
    ki_testing.on_jira_testing("GIAT-903", DESC)
    apply_outcome({"run_id": b.run_id, "result": "success", "trigger": "guard"}, actor="guard")
    from genie_ai.sla import add_business_days

    ki_testing.tick(now=add_business_days(utcnow(), 1) + timedelta(hours=1))  # just past 1 business day, any weekday
    with session_scope() as s:
        reminders = list(s.scalars(select(Notification.targets).where(Notification.kind == "ki_testing_reminder",
                                                                      Notification.ref == "GIAT-903")))
    assert len(reminders) == 1 and "user:t1" in str(reminders[0])  # only the user who has not rerun
    ki_testing.tick(now=utcnow() + timedelta(days=5))
    ki_testing.tick(now=utcnow() + timedelta(days=6))
    assert len(_mails("ki_testing_overdue", "GIAT-903")) == 1
    assert _status(ki_id) == "in_testing"  # the team closes it by hand
    from genie_ai.intake import lifecycle

    with session_scope() as s:
        s.get(Incident, a2.id).wait_from = utcnow() - timedelta(days=9)
    lifecycle.expire_waiting()
    with session_scope() as s:  # testing waits: no automatic "did not rerun" close
        assert s.get(Incident, a2.id).state == "TICKET_RESOLVED"
    assert ki_testing.send_reminder(ki_id, "l2") == 1


def test_testing_settings_and_access():
    v = ki_testing.set_settings({"testing_statuses": ["In Testing", "UAT"], "reminder_business_days": 1}, "mgr")
    assert ki_testing.is_testing_status("uat") and not ki_testing.is_testing_status("Done")
    ki_testing.set_settings({"testing_statuses": ["In Testing"]}, "mgr")
    assert v["team_notice_business_days"] == 2
    assert allowed("admin", "POST", "/known-issues/5/testing-reminder")
    assert not allowed("admin", "PUT", "/known-issues/testing-settings")
    assert allowed("manager", "PUT", "/known-issues/testing-settings")
    assert not allowed("viewer", "POST", "/known-issues/5/testing-reminder")
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Notification)) >= 0


def test_in_testing_tells_genieguard_the_fix_is_ready_and_moving_back_undoes_it():
    """GenieGuard's status file must say 'run again' as soon as the ticket is In Testing – not only at Done."""
    import json

    from genie_ai.config import get_settings
    from genie_ai.connectors.storage import get_store

    a = _run("KIT_GG", "Task A", "g1", DEFECT, origin="guard")
    b = _run("KIT_GG", "Task B", "g2", DEFECT, origin="guard")
    with session_scope() as s:
        ki_id = s.get(Incident, b.id).known_issue_id
    known_issues.confirm(ki_id, "l2", jira_key="GIAT-904")
    store = get_store(get_settings())

    def doc(run):
        return json.loads(store.get(f"incidents/status/{run.run_id}.json"))

    before = doc(a)
    assert before["state"] != "FIX_READY"
    ki_testing.on_jira_testing("GIAT-904", DESC)
    for run in (a, b):
        d = doc(run)
        assert d["state"] == "FIX_READY" and d["rerun"]["allowed"] and d["rerun"]["mode"] == "offer"
        assert "run the task again" in d["message"].lower() and not d["ticket"]["recommended"]
    ki_testing.on_jira_left_testing("GIAT-904")  # L2 took the fix back
    assert doc(a)["state"] == before["state"] and doc(a)["title"] == before["title"]
    known_issues.on_jira_done("GIAT-904", "Fixed", DESC)  # straight to Done, no testing round
    assert doc(b)["state"] == "FIX_READY" and doc(b)["title"].startswith("Fixed")
