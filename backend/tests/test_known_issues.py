"""Known issues: same root cause across users and tasks → one record, one Jira ticket, users told it is known."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from genie_ai import known_issues
from genie_ai.db import Incident, KnownIssue, Notification, TicketRequest, session_scope
from genie_ai.intake.followup import create_ticket_request
from genie_ai.intake.processor import process_run
from tests.test_triage import log, rid

LOCKED = log("[INFO] : Opening input workbook;",
             "[ERROR] : System.IO.IOException: The process cannot access the file 'C:\\in\\book.xlsx' because it is "
             "being used by another process.;")
DEFECT = log("[INFO] : Running Allocation step;",
             "[ERROR] : System.ArgumentOutOfRangeException: Index was out of range. Must be non-negative;",
             "   at Bot.Alloc.Split(Int32 n) in C:\\src\\Alloc.cs:line 88;")


def _run(bot, task, user, data, origin="log_fallback"):
    return process_run(rid(), {"bot": bot, "task": task, "user_id": user}, data, origin=origin)


def test_user_side_errors_become_a_known_issue_only_as_a_pattern():
    bot = "KI_LOCK"
    a = _run(bot, "Fidessa GBM", "e1", LOCKED)
    b = _run(bot, "Fidessa GBM", "e2", LOCKED)
    assert a.category == "ENVIRONMENT" and a.rule_id == "FILE_LOCKED"
    with session_scope() as s:
        assert s.get(Incident, b.id).known_issue_id is None  # 2 users: still each user's own PC
    c = _run(bot, "Treats Korea", "e3", LOCKED)  # 3rd user (another task) → pattern → proposed to L2
    with session_scope() as s:
        ids = {s.get(Incident, i.id).known_issue_id for i in (a, b, c)}
    assert len(ids) == 1 and None not in ids
    ki = known_issues.get(ids.pop())
    assert ki["status"] == "confirmed" and ki["runs"] == 3 and ki["users"] == 3 and ki["match_kind"] == "rule"
    assert ki["confidence"] == "high" and not ki["needs_check"]  # grouped automatically – no L2 confirmation
    assert ki["tasks"] == ["Fidessa GBM", "Treats Korea"]
    doc = process_run(rid(), {"bot": bot, "user_id": "e4"}, LOCKED).decision  # active straight away, no ticket yet
    assert doc["known_issue"]["jira_key"] == "" and "Other users have hit this problem too" in doc["message"]
    assert doc["ticket"].get("action") != "add_me"


def test_defect_across_tasks_one_ticket_and_new_users_are_told(monkeypatch):
    from genie_ai.api.main import create_app

    bot = "KI_DEFECT"
    first = _run(bot, "DMDS Bond Set-up", "u1", DEFECT)
    with session_scope() as s:
        assert s.get(Incident, first.id).known_issue_id is None  # one run: nothing to group yet
    second = _run(bot, "MF Task", "u2", DEFECT)  # same error, other task, other user → proposed
    with session_scope() as s:
        ki_id = s.get(Incident, second.id).known_issue_id
        assert ki_id and s.get(Incident, first.id).known_issue_id == ki_id
        assert s.get(KnownIssue, ki_id).match_kind == "error"

    with TestClient(create_app()) as c:
        lst = c.get("/api/v1/known-issues?status=open").json()
        assert any(k["id"] == ki_id and k["status"] == "confirmed" for k in lst["items"])  # grouped automatically
        # L2 confirms by linking a ticket they already have, and writes a workaround for users
        bad = c.post(f"/api/v1/known-issues/{ki_id}/confirm", json={})
        assert bad.status_code == 400
        ok = c.post(f"/api/v1/known-issues/{ki_id}/confirm",
                    json={"jira_key": "giat-42", "workaround": "Split the input file for jane.doe@example.com"})
        assert ok.status_code == 200, ok.text
        d = ok.json()
        assert d["status"] == "confirmed" and d["jira_key"] == "GIAT-42" and "jane.doe" not in d["workaround"]
        assert [i["user"] for i in d["incidents"]] == ["User 1", "User 2"]  # no employee numbers in the console

        # a new user hits the same issue: told it is known, no new ticket, "add me" instead of "raise"
        third = _run(bot, "MF Task", "u3", DEFECT)
        doc = third.decision
        assert doc["known_issue"]["jira_key"] == "GIAT-42" and "known issue (GIAT-42)" in doc["message"]
        assert doc["ticket"]["action"] == "add_me" and doc["ticket"]["recommended"] is False
        assert doc["user_steps"][0].startswith("Split the input file")
        tr_id = create_ticket_request(third.run_id, source="user", user_id="u3")
        with session_scope() as s:
            tr = s.get(TicketRequest, tr_id)
            assert tr.status == "linked" and tr.jira_key == "GIAT-42"
            sent = [n.dedupe_key for n in s.scalars(select(Notification).where(Notification.kind == "known_issue_user"))]
        assert {f"known_issue:{ki_id}:GIAT-42:user:{u}" for u in ("u1", "u2", "u3")} <= set(sent)  # once per user

        inc_list = c.get(f"/api/v1/incidents?known_issue={ki_id}").json()
        assert inc_list["total"] == 3 and all(i["known_issue_id"] == ki_id for i in inc_list["items"])

        # daily summary to Jira instead of one comment per run
        class FakeJira:
            comments: list = []

            def comment(self, key, body):
                FakeJira.comments.append((key, body))

        monkeypatch.setenv("GENIE_JIRA_ENABLED", "true")
        from genie_ai.config import get_settings
        get_settings.cache_clear()
        with session_scope() as s:
            s.get(KnownIssue, ki_id).last_digest_at = None
        assert known_issues.digest(FakeJira())["comments"] >= 1
        key, body = FakeJira.comments[-1]
        assert key == "GIAT-42" and "3 more failed run(s)" in body and "u1" not in body
        assert known_issues.digest(FakeJira())["comments"] == 0  # not again within the period

        # Jira resolved → everyone told; the same error again → regression on the same record
        known_issues.on_jira_done("GIAT-42", "Fixed", "Problem statement: x\nResolution description: Patched the "
                                                      "bond parser for user 90000001 and redeployed.")
        k = known_issues.get(ki_id)
        assert k["status"] == "fix_released" and k["fix_text"].startswith("Patched the bond parser")
        assert "90000001" not in k["fix_text"]  # masked before it is stored or emailed
        again = _run(bot, "DMDS Bond Set-up", "u4", DEFECT)
        with session_scope() as s:
            assert s.get(Incident, again.id).known_issue_id == ki_id
            k = s.get(KnownIssue, ki_id)
            assert k.status == "regression" and k.regression is True  # L2 decides; users not told yet
            kinds = {n.kind for n in s.scalars(select(Notification))}
        assert {"known_issue_resolved", "known_issue_regression"} <= kinds

        # L2 can move an incident out and merge / dismiss issues
        assert c.post(f"/api/v1/incidents/{again.id}/known-issue", json={"known_issue_id": None}).status_code == 200
        assert c.post(f"/api/v1/known-issues/{ki_id}/merge", json={"into_id": ki_id}).status_code == 400


def test_rebuild_groups_existing_incidents():
    bot = "KI_REBUILD"
    known_issues_enabled = known_issues.get_settings().known_issues_enabled
    assert known_issues_enabled
    a = _run(bot, "T1", "r1", DEFECT)
    with session_scope() as s:
        s.get(Incident, a.id).known_issue_id = None
    b = _run(bot, "T2", "r2", DEFECT)
    with session_scope() as s:
        for i in (a, b):
            s.get(Incident, i.id).known_issue_id = None
        s.query(KnownIssue).filter(KnownIssue.bot == bot).delete()
    out = known_issues.rebuild("tester")
    assert out["grouped"] >= 1
    with session_scope() as s:
        assert s.get(Incident, a.id).known_issue_id and s.get(Incident, a.id).known_issue_id == s.get(Incident, b.id).known_issue_id


def _confirmed_issue(bot: str, key: str):
    a = _run(bot, "Task A", "w1", DEFECT)
    b = _run(bot, "Task B", "w2", DEFECT)
    with session_scope() as s:
        ki_id = s.get(Incident, b.id).known_issue_id
    known_issues.confirm(ki_id, "l2", jira_key=key)
    return ki_id, a, b


def test_jira_done_fixed_waits_for_reruns_then_verifies():
    from datetime import timedelta

    from genie_ai.db import utcnow
    from genie_ai.intake.followup import apply_outcome

    ki_id, a, b = _confirmed_issue("KI_FIX", "GIAT-77")
    from genie_ai.intake.followup import create_ticket_request

    for inc, user in ((a, "w1"), (b, "w2")):  # both on the ticket (Add me): only they get "fixed – please rerun"
        create_ticket_request(inc.run_id, source="user", user_id=user)
    known_issues.on_jira_done("GIAT-77", "Done", "*Problem statement:* index error\n"
                                                 "*Resolution description:* Bot 2.4.1 deployed with the split fix.")
    with session_scope() as s:
        assert {s.get(Incident, i.id).state for i in (a, b)} == {"TICKET_RESOLVED"}
        mails = [n for n in s.scalars(select(Notification).where(Notification.kind == "known_issue_resolved",
                                                                  Notification.ref == "GIAT-77"))]
    assert len(mails) == 2  # one per user, whatever the number of runs
    body = mails[0].body_html
    assert body.index("What was done: Bot 2.4.1 deployed") < body.index("Please do this now")  # fix text, then rerun

    apply_outcome({"run_id": a.run_id, "result": "success", "trigger": "next log"}, actor="log")
    assert known_issues.finalize()["verified"] == 0  # w2 has not rerun yet
    with session_scope() as s:  # w2 never reruns: after 2 days the wait ends
        s.get(Incident, b.id).wait_from = utcnow() - timedelta(days=3)
    assert known_issues.finalize()["verified"] == 1
    k = known_issues.get(ki_id)
    assert k["status"] == "resolved" and k["fix_check"] == {"waiting": 0, "rerun_ok": 1, "rerun_failed": 0,
                                                            "no_rerun": 1}


def test_closed_without_fix_regression_and_l2_decisions():
    ki_id, a, _ = _confirmed_issue("KI_WONT", "GIAT-78")
    known_issues.on_jira_done("GIAT-78", "Won't Do")
    with session_scope() as s:
        assert s.get(KnownIssue, ki_id).status == "closed_not_fixed"
        assert s.get(Incident, a.id).state == "TICKET_RAISED"  # users are not told "fixed"
        kinds = [n.kind for n in s.scalars(select(Notification).where(Notification.ref == "GIAT-78"))]
    assert "known_issue_not_fixed" in kinds and "known_issue_resolved" not in kinds

    # Reopened in Jira → open again, no user emails
    known_issues.on_jira_reopened("GIAT-78")
    assert known_issues.get(ki_id)["status"] == "confirmed"

    # Fixed, then the same error again → regression, L2 raises a new ticket linked to the old one
    known_issues.on_jira_done("GIAT-78", "Fixed")
    again = _run("KI_WONT", "Task A", "w3", DEFECT)
    with session_scope() as s:
        assert s.get(KnownIssue, ki_id).status == "regression"
    ki_doc = again.decision["known_issue"]  # users are told L2 was alerted – no ticket to raise
    assert ki_doc["regression"] and again.decision["ticket"]["recommended"] is False
    assert again.decision["ticket"]["action"] == "none" and "came back after GIAT-78" in again.decision["message"]
    d = known_issues.after_fix(ki_id, "l2", action="new", jira_key="GIAT-90")
    assert d["status"] == "confirmed" and d["jira_key"] == "GIAT-90" and d["previous_keys"] == ["GIAT-78"]
    with session_scope() as s:
        sent = {n.dedupe_key for n in s.scalars(select(Notification).where(Notification.kind == "known_issue_user"))}
    assert f"known_issue:{ki_id}:GIAT-90:user:w3" in sent  # the user after the fix hears about the new ticket

    # Or: reopen the same ticket
    known_issues.on_jira_done("GIAT-90", "Fixed")
    _run("KI_WONT", "Task B", "w4", DEFECT)
    d = known_issues.after_fix(ki_id, "l2", action="reopen")
    assert d["status"] == "confirmed" and d["jira_key"] == "GIAT-90" and d["reopened_in_jira"] is False


class FakeJira:
    def __init__(self):
        self.calls = []

    def comment(self, key, body):
        self.calls.append(("comment", key, body))

    def link(self, new, old, link_type="Relates"):
        self.calls.append(("link", new, old))

    def reopen(self, key):  # must never be used: the service never changes a ticket's status
        raise AssertionError("reopen must not be called")


def test_single_ticket_comes_back_regression_email_once_and_no_ticket_offer(monkeypatch):
    from datetime import timedelta

    from genie_ai.db import JiraTicket, utcnow
    from genie_ai.integrations import jira

    first = _run("REGR1", "Task A", "r1", DEFECT)
    with session_scope() as s:
        inc = s.get(Incident, first.id)
        s.add(TicketRequest(incident_id=inc.id, run_id=inc.run_id, status="raised", jira_key="GIAT-501"))
        s.add(JiraTicket(key="GIAT-501", bot="REGR1", task="Task A", signature=inc.signature, status="Done",
                         status_category="done", resolution="Fixed", created_at=utcnow() - timedelta(days=2),
                         done_at=utcnow() - timedelta(days=1)))
        inc.state = "RESOLVED"
    again = _run("REGR1", "Task A", "r2", DEFECT)
    assert again.decision["known_issue"]["regression"] and again.decision["ticket"]["recommended"] is False
    with session_scope() as s:
        ki = s.get(KnownIssue, s.get(Incident, again.id).known_issue_id)
        assert ki.status == "regression" and ki.jira_key == "GIAT-501"
        assert s.get(Incident, first.id).known_issue_id == ki.id  # the old incident joins it
        ki_id = ki.id
    third = _run("REGR1", "Task A", "r3", DEFECT)
    with session_scope() as s:
        assert s.get(Incident, third.id).known_issue_id == ki_id
        mails = list(s.scalars(select(Notification).where(Notification.kind == "known_issue_regression",
                                                          Notification.ref == "GIAT-501")))
    assert len(mails) == 1 and mails[0].targets == ["prod_support"]  # the Genie team, once

    # L2: new ticket linked to the old one (Jira link + a comment on both)
    fake = FakeJira()
    monkeypatch.setattr("genie_ai.connectors.jira.JiraClient", lambda *a, **k: fake)
    monkeypatch.setattr(jira, "create_known_issue_ticket", lambda ki_id, actor, regression_of="": "GIAT-502")
    from genie_ai.config import get_settings
    monkeypatch.setattr(get_settings(), "jira_enabled", True)
    d = known_issues.after_fix(ki_id, "l2", action="new")
    assert d["jira_key"] == "GIAT-502" and d["previous_keys"] == ["GIAT-501"]
    assert ("link", "GIAT-502", "GIAT-501") in fake.calls
    assert {c[1] for c in fake.calls if c[0] == "comment"} == {"GIAT-501", "GIAT-502"}


def test_reopen_is_comment_only(monkeypatch):
    ki_id, _, _ = _confirmed_issue("REGR2", "GIAT-610")
    known_issues.on_jira_done("GIAT-610", "Fixed")
    _run("REGR2", "Task C", "r9", DEFECT)
    fake = FakeJira()
    monkeypatch.setattr("genie_ai.connectors.jira.JiraClient", lambda *a, **k: fake)
    from genie_ai.config import get_settings
    monkeypatch.setattr(get_settings(), "jira_enabled", True)
    d = known_issues.after_fix(ki_id, "l2", action="reopen")
    assert d["status"] == "confirmed" and d["reopened_in_jira"] is False and "never changes" in d["jira_note"]
    assert [c[0] for c in fake.calls] == ["comment"] and "came back" in fake.calls[0][2]


def test_incident_shows_the_known_issue_jira_status(client):
    from genie_ai.db import JiraTicket

    ki_id, a, _ = _confirmed_issue("REGR3", "GIAT-700")
    with session_scope() as s:
        s.merge(JiraTicket(key="GIAT-700", bot="REGR3", signature=f"ki-{ki_id}", status="Done",
                           status_category="done", resolution="Fixed"))
    j = client.get(f"/api/v1/incidents/{a.id}").json()["jira"]
    assert j["key"] == "GIAT-700" and j["status"] == "Done (Fixed)" and j["via_known_issue"]
    rows = client.get("/api/v1/known-issues?status=open").json()["items"]
    assert any(r["id"] == ki_id and r["jira_status"] == "Done (Fixed)" for r in rows)


def test_startup_repair_flags_missed_regressions(monkeypatch):
    from datetime import timedelta

    from genie_ai.db import JiraTicket, utcnow

    first = _run("REGR4", "Task A", "q1", DEFECT)
    with session_scope() as s:
        inc = s.get(Incident, first.id)
        s.add(TicketRequest(incident_id=inc.id, run_id=inc.run_id, status="raised", jira_key="GIAT-801"))
        s.add(JiraTicket(key="GIAT-801", bot="REGR4", task="Task A", signature=inc.signature, status="Done",
                         status_category="done", resolution="Fixed", created_at=utcnow() - timedelta(days=3),
                         done_at=utcnow() - timedelta(days=2)))
    monkeypatch.setattr(known_issues, "after_incident", lambda *a, **k: None)  # as before this release
    missed = _run("REGR4", "Task A", "q2", DEFECT)
    monkeypatch.undo()
    with session_scope() as s:
        assert s.get(Incident, missed.id).known_issue_id is None
    assert known_issues.repair_missed_regressions() >= 1
    with session_scope() as s:
        ki = s.get(KnownIssue, s.get(Incident, missed.id).known_issue_id)
        assert ki.status == "regression" and ki.jira_key == "GIAT-801"
    assert known_issues.repair_missed_regressions() == 0  # once only


def test_l2_checks_the_l1_answer_once_for_the_whole_group(client):
    from genie_ai.db import VerifiedAnswer

    bot = "KI_L1CHECK"
    a = _run(bot, "T1", "c1", DEFECT)
    b = _run(bot, "T2", "c2", DEFECT)
    with session_scope() as s:
        ki_id = s.get(Incident, a.id).known_issue_id
        assert ki_id and s.get(Incident, b.id).known_issue_id == ki_id
    h = {"X-Requested-With": "genie"}
    q = client.get("/api/v1/review/queue", headers=h).json()
    assert any(k["id"] == ki_id and k["l1_checked"] == "" for k in q["known_issues"])  # not checked yet
    detail = client.get(f"/api/v1/known-issues/{ki_id}", headers=h).json()
    assert detail["l1_answers"] and detail["l1_answers"][0]["runs"] == 2 and detail["l1_check"] is None

    # wrong needs a category and corrected steps
    r = client.post(f"/api/v1/known-issues/{ki_id}/l1-check", headers=h, json={"verdict": "wrong"})
    assert r.status_code == 400
    r = client.post(f"/api/v1/known-issues/{ki_id}/l1-check", headers=h,
                    json={"verdict": "wrong", "corrected_category": "DATA", "approve": True,
                          "steps": ["Check the allocation file has no blank fund rows", "Run the task again"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["l1_check"]["verdict"] == "wrong" and out["category"] == "DATA"
    assert "blank fund rows" in out["workaround"] and out["l1_check"]["approved"]
    with session_scope() as s:
        for i in (a, b):
            inc = s.get(Incident, i.id)
            assert inc.review_verdict == "wrong" and inc.corrected_category == "DATA"
        va = s.get(VerifiedAnswer, s.get(Incident, a.id).signature)
        assert va is not None and va.answer["category"] == "DATA" and va.enabled

    # a later run joining the group takes the same verdict
    c = _run(bot, "T3", "c3", DEFECT)
    with session_scope() as s:
        inc = s.get(Incident, c.id)
        if inc.known_issue_id == ki_id:
            assert inc.review_verdict == "wrong"
    q = client.get("/api/v1/review/queue", headers=h).json()
    assert not any(k["id"] == ki_id and k["status"] == "proposed" and k["l1_checked"] == "" for k in q["known_issues"])

    # personal data in the steps is refused / masked
    r = client.post(f"/api/v1/known-issues/{ki_id}/l1-check", headers=h,
                    json={"verdict": "partial", "steps": ["Ask john.smith@example.com to unlock it"]})
    assert r.status_code == 200 and "john.smith" not in r.json()["workaround"]
    # don't let the approved answer leak into other tests that use the same error text
    with session_scope() as s:
        for sig in r.json()["l1_check"].get("approved", []) or out["l1_check"]["approved"]:
            va = s.get(VerifiedAnswer, sig)
            if va is not None:
                s.delete(va)


def test_grouping_settings_and_grouping_check(client):
    h = {"X-Requested-With": "genie"}
    st = client.get("/api/v1/known-issues/grouping-settings", headers=h).json()
    assert st["similar"] > st["suggest"] and st["auto_ticket"] is True and st["auto_ticket_users"] == 3
    bad = client.put("/api/v1/known-issues/grouping-settings", headers=h, json={**st, "similar": 0.5, "suggest": 0.9})
    assert bad.status_code == 400
    ok = client.put("/api/v1/known-issues/grouping-settings", headers=h, json={**st, "auto_ticket_users": 4})
    assert ok.status_code == 200 and known_issues.grouping_settings()["auto_ticket_users"] == 4
    client.put("/api/v1/known-issues/grouping-settings", headers=h, json=st)

    a = _run("KI_CHECK", "T1", "g1", DEFECT)
    _run("KI_CHECK", "T2", "g2", DEFECT)
    with session_scope() as s:
        ki = s.get(KnownIssue, s.get(Incident, a.id).known_issue_id)
        ki.needs_check, ki_id = True, ki.id
    r = client.post(f"/api/v1/known-issues/{ki_id}/grouping-ok", headers=h)
    assert r.status_code == 200 and r.json()["needs_check"] is False
    d = client.get(f"/api/v1/known-issues/{ki_id}", headers=h).json()
    assert d["confidence"] == "high" and d["auto"] is True and {i["how"] for i in d["incidents"]} != {""}


def test_issues_waiting_for_l2_become_active_once():
    from genie_ai.db import ControlSetting

    with session_scope() as s:
        s.add(KnownIssue(bot="KI_OLD", title="old", match_kind="error", match_key="x", status="proposed"))
        row = s.get(ControlSetting, "ki_auto_activated_v1")
        if row is not None:
            s.delete(row)
    assert known_issues.activate_proposed() >= 1
    with session_scope() as s:
        ki = s.scalar(select(KnownIssue).where(KnownIssue.bot == "KI_OLD"))
        assert ki.status == "confirmed" and ki.confirmed_by == "auto"
    assert known_issues.activate_proposed() == 0  # only once
