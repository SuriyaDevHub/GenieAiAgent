"""Systems, outages, known-error rules and known-issue conditions live in the database and are edited by L2."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select

from genie_ai import rules_store
from genie_ai.api.deps import User
from genie_ai.api.routers.rules import DeclareIn, declare_outage, recover_outage
from genie_ai.config import get_settings
from genie_ai.db import DependencyIncident, Incident, KnownIssue, RuleDef, SystemDef, init_db, session_scope
from genie_ai.intake.processor import process_run
from genie_ai.triage.knowledge import get_knowledge
from tests.test_triage import log, rid

ODD = log("[INFO] : Loading counterparty list;",
          "[ERROR] : Genie.Bot.CounterpartyException: Counterparty feed returned no rows for the cut-off;")


def _knowledge():
    init_db()
    return get_knowledge(get_settings(), reload=True)


def test_yaml_is_seeded_once_and_the_database_wins():
    k = _knowledge()
    assert k.source == "database" and "ICON" in k.dependencies and any(r.id == "FILE_LOCKED" for r in k.rules)
    with session_scope() as s:
        n = len(list(s.scalars(select(RuleDef))))
    assert rules_store.seed_if_needed(get_settings()) is False  # never imported twice
    with session_scope() as s:
        assert len(list(s.scalars(select(RuleDef)))) == n
        assert s.get(SystemDef, "ICON").data["regex"]


def test_new_rule_applies_immediately_with_versions_and_restore():
    _knowledge()
    before = process_run(rid(), {"bot": "RS_BOT", "task": "T1", "user_id": "u1"}, ODD)
    assert before.source != "rule"
    data = {"category": "DATA", "title": "Counterparty feed was empty",
            "message": "The counterparty feed had no rows for today's cut-off.",
            "user_steps": ["Wait for the feed (usually 10 minutes)", "Run the task again"],
            "match": {"exception_types": ["CounterpartyException"], "message_contains": ["returned no rows"]}}
    out = rules_store.save("rule", "CPTY_EMPTY", data, "l2.user")
    assert out["version"] == 1
    after = process_run(rid(), {"bot": "RS_BOT", "task": "T1", "user_id": "u2"}, ODD)
    assert after.source == "rule" and after.rule_id == "CPTY_EMPTY" and after.category == "DATA"

    data["title"] = "Counterparty feed empty (edited)"
    assert rules_store.save("rule", "CPTY_EMPTY", data, "l2.user")["version"] == 2
    rules_store.restore("rule", "CPTY_EMPTY", 1, "l2.user")
    hist = rules_store.history("rule", "CPTY_EMPTY")
    assert [h["action"] for h in hist][:3] == ["restored", "saved", "created"]
    assert hist[0]["data"]["title"] == "Counterparty feed was empty"

    rules_store.set_active("rule", "CPTY_EMPTY", False, "l2.user")
    off = process_run(rid(), {"bot": "RS_BOT", "task": "T1", "user_id": "u3"}, ODD)
    assert off.rule_id != "CPTY_EMPTY"


def test_task_limited_rule_only_matches_that_task():
    _knowledge()
    rules_store.save("rule", "CPTY_T2", {"category": "DATA", "title": "t2 only",
                                         "match": {"message_contains": ["returned no rows"], "tasks": ["T2"]}}, "l2")
    assert process_run(rid(), {"bot": "RS_TASK", "task": "T2", "user_id": "u"}, ODD).rule_id == "CPTY_T2"
    assert process_run(rid(), {"bot": "RS_TASK", "task": "T3", "user_id": "u"}, ODD).rule_id != "CPTY_T2"
    rules_store.set_active("rule", "CPTY_T2", False, "l2")


@pytest.mark.parametrize("match, why", [
    ({}, "at least one condition"),
    ({"message_regex": "([a-z"}, "not a valid regular expression"),
    ({"message_regex": "(a+)+$"}, "nested repetition"),
    ({"message_contains": ["user 90000001 failed"]}, "personal data"),
    ({"message_contains": ["mail john.smith@example.com"]}, "personal data"),
    ({"failure_type": "EXPLODED"}, "Failure type"),
])
def test_bad_rules_are_refused(match, why):
    _knowledge()
    with pytest.raises(rules_store.RuleError, match=why):
        rules_store.save("rule", "BAD_RULE", {"category": "DATA", "match": match}, "l2")
    with session_scope() as s:
        assert s.get(RuleDef, "BAD_RULE") is None


def test_rule_test_shows_what_it_would_match():
    _knowledge()
    process_run(rid(), {"bot": "RS_TEST", "task": "T1", "user_id": "u1"}, ODD)
    out = rules_store.test_match({"message_contains": ["counterparty feed"]})
    assert out["matched"] >= 1 and all(i["bot"] for i in out["incidents"])
    assert rules_store.test_match({"message_contains": ["nothing like this anywhere"]})["warning"]


def test_outage_contacts_may_declare_and_users_get_the_declared_message():
    _knowledge()
    rules_store.save("system", "CPTY_FEED", {"name": "Counterparty feed", "owner_team": "Ref Data",
                                             "used_by": ["RS_OUT"], "contains": ["Counterparty feed"],
                                             "outage_contacts": ["ref.data.lead"]}, "l2")
    stranger, contact = User(id="someone.else", roles=("viewer",)), User(id="ref.data.lead", roles=("viewer",))
    with pytest.raises(HTTPException) as e:
        declare_outage("CPTY_FEED", DeclareIn(), stranger)
    assert e.value.status_code == 403
    with pytest.raises(HTTPException, match="personal data"):
        declare_outage("CPTY_FEED", DeclareIn(user_message="ask user 90000001"), contact)
    di = declare_outage("CPTY_FEED", DeclareIn(user_message="The counterparty feed is late today.", eta="11:30"),
                        contact)
    inc = process_run(rid(), {"bot": "RS_OUT", "task": "T1", "user_id": "u1", "mode": "unattended"}, ODD)
    assert inc.source == "dependency" and inc.category == "EXTERNAL_DEPENDENCY"
    assert "late today" in inc.decision["message"] and "11:30" in inc.decision["message"]
    assert inc.decision["rerun"]["mode"] == "on_recovery"
    with pytest.raises(HTTPException):
        recover_outage(di["id"], stranger)
    recover_outage(di["id"], contact)
    with session_scope() as s:
        assert s.get(DependencyIncident, di["id"]).state == "RECOVERED"
    rules_store.set_active("system", "CPTY_FEED", False, "l2")


def test_outage_blocks_auto_rerun_of_other_errors_in_tasks_that_use_the_system():
    _knowledge()
    rules_store.save("system", "RS_SYS", {"name": "Settlement hub", "used_by": ["RS_BLOCK"]}, "l2")
    locked = log("[ERROR] : System.IO.IOException: The process cannot access the file 'C:\\x.xlsx' because it is "
                 "being used by another process.;")
    di = declare_outage("RS_SYS", DeclareIn(), User(id="l2", roles=("admin",)))
    inc = process_run(rid(), {"bot": "RS_BLOCK", "task": "T", "user_id": "u", "mode": "unattended"}, locked)
    assert inc.decision["rerun"]["allowed"] is False and "Settlement hub" in inc.decision["rerun"]["reason"]
    recover_outage(di["id"], User(id="l2", roles=("admin",)))
    rules_store.set_active("system", "RS_SYS", False, "l2")


def test_known_issue_conditions_answer_before_the_ai():
    from genie_ai import known_issues

    _knowledge()
    with session_scope() as s:
        ki = KnownIssue(bot="RS_KI", match_kind="error", match_key="x", title="Counterparty feed empty at cut-off",
                        category="BOT_DEFECT", status="confirmed", jira_key="GEN-77",
                        workaround="Run the task after 10:15")
        s.add(ki)
        s.flush()
        ki_id = ki.id
    with TestClient(__import__("genie_ai.api.main", fromlist=["create_app"]).create_app()) as c:
        bad = c.put(f"/api/v1/known-issues/{ki_id}/conditions", json={"conditions": [{"message_regex": "(x"}]})
        assert bad.status_code == 400
        ok = c.put(f"/api/v1/known-issues/{ki_id}/conditions",
                   json={"conditions": [{"message_contains": ["returned no rows for the cut-off"]}]})
        assert ok.status_code == 200
    known_issues.reset_condition_cache()
    inc = process_run(rid(), {"bot": "RS_KI", "task": "T9", "user_id": "u1"}, ODD)
    assert inc.source == "known_issue" and inc.decision["answered_by"].startswith("Known issue (L2) – GEN-77")
    assert "Run the task after 10:15" in inc.decision["user_steps"]
    with session_scope() as s:
        assert s.get(Incident, inc.id).known_issue_id == ki_id
    other = process_run(rid(), {"bot": "RS_OTHER", "task": "T9", "user_id": "u1"}, ODD)  # other bot: not matched
    assert other.source != "known_issue"


def test_export_and_import_preview():
    _knowledge()
    doc = rules_store.export_all()
    assert doc["format"] == "genie-knowledge-v1" and doc["rules"] and doc["systems"]
    assert rules_store.import_all(doc, "mgr")["changes"] == []  # same content → nothing to change
    doc["rules"][0]["data"]["title"] = "Changed in UAT"
    preview = rules_store.import_all(doc, "mgr")
    assert preview == {"applied": False, "changes": [{"kind": "rule", "id": doc["rules"][0]["id"], "change": "changed"}]}
    with pytest.raises(rules_store.RuleError):
        rules_store.import_all({"format": "other"}, "mgr")


def test_api_and_permissions():
    from genie_ai import auth
    from genie_ai.api.main import create_app

    assert auth.required_role("PUT", "/rules/X") == "admin"
    assert auth.required_role("POST", "/systems/ICON/declare") == "viewer"  # checked against outage contacts
    assert auth.required_role("POST", "/rules-import") == "manager"
    with TestClient(create_app()) as c:
        r = c.get("/api/v1/systems").json()
        assert any(x["id"] == "ICON" for x in r["systems"]) and r["can_edit"] is True
        assert c.get("/api/v1/rules").json()["rules"]
        bad = c.put("/api/v1/rules/X1", json={"data": {"category": "NOPE", "match": {"message_contains": ["x"]}}})
        assert bad.status_code == 400 and "Category" in bad.json()["detail"]
        assert c.get("/api/v1/rules/FILE_LOCKED/versions").json()["versions"]


ACCESS_LOG = log("[INFO] : Downloading task MF Task;",
                 "[ERROR] : Genie.Wrapper.TaskAccessException: Entitlement check failed for 'MF Task';")


def test_known_error_cards_access_and_ai_actions_and_glossary_merge(client):
    from genie_ai import learning
    from genie_ai.db import ControlSetting, GlossaryEntry

    _knowledge()
    with pytest.raises(rules_store.RuleError, match="what access"):
        rules_store.save("rule", "NO_ACCESS_X", {"action": "access", "match": {"exception_types": ["X"]}}, "l2")
    rules_store.save("rule", "TASK_ACCESS", {"action": "access", "access_needed": "IM bot – the task",
                                             "meaning": "The wrapper refused the task download: no entitlement",
                                             "match": {"exception_types": ["TaskAccessException"]}}, "l2")
    inc = process_run(rid(), {"bot": "RS_ACC", "task": "MF Task", "user_id": "4520011"}, ACCESS_LOG)
    assert inc.rule_id == "TASK_ACCESS" and inc.category == "ACCESS"
    with session_scope() as s:
        doc = s.get(Incident, inc.id).decision
        assert doc["access"] == {"needed": "IM bot – the task", "can_request": True}
        assert "Request access" in " ".join(doc["user_steps"])
        assert s.get(Incident, inc.id).known_issue_id is None
    # "AI answers with meaning": not an answer, but the meaning reaches the AI like the old glossary
    rules_store.save("rule", "EXPLAIN_CPTY", {"action": "ai", "meaning": "The desk has no counterparty mapping",
                                              "match": {"exception_types": ["CounterpartyException"]}}, "l2")
    k = _knowledge()
    assert k.match_rule(exception_type="Genie.Bot.CounterpartyException", message="x", text="x", failure_type="", bot="B") is None
    assert learning.glossary_for("Genie.Bot.CounterpartyException")[0]["meaning"] == "The desk has no counterparty mapping"
    # glossary entries become cards once
    with session_scope() as s:
        s.add(GlossaryEntry(name="Genie.Bot.FeedException", meaning="The price feed file is late", category="DATA"))
        row = s.get(ControlSetting, rules_store.GLOSSARY_MERGED_KEY)
        if row:
            s.delete(row)
    assert rules_store.merge_glossary_once() >= 1
    with session_scope() as s:
        card = s.get(RuleDef, "EXPLAIN_FeedException")
        assert card.data["action"] == "ai" and card.data["meaning"] == "The price feed file is late"
        assert s.scalar(select(GlossaryEntry).where(GlossaryEntry.name == "Genie.Bot.FeedException")).active is False
    assert rules_store.merge_glossary_once() == 0
    # seen but not explained
    un = client.get("/api/v1/known-errors/unexplained").json()["items"]
    assert all(u["type"] != "TaskAccessException" for u in un)
    assert client.post("/api/v1/known-errors/ai-draft/estimate", json={"exception_type": "CounterpartyException"}).json()["tokens"] > 0
    for r in ("EXPLAIN_CPTY", "TASK_ACCESS", "EXPLAIN_FeedException"):  # tests share one database
        rules_store.set_active("rule", r, False, "test")


def test_request_access_one_jira_per_user_task_and_granted_email(monkeypatch):
    from genie_ai import access_requests
    from genie_ai.db import JiraTicket, Notification, TicketRequest
    from genie_ai.intake.followup import create_ticket_request
    from genie_ai.integrations import jira as jira_int

    _knowledge()
    msg = log("[INFO] : Downloading task Price Upload;",
              "[ERROR] : Genie.Wrapper.TaskAccessException: Task download refused: user is not entitled to 'Price Upload';")
    a = process_run(rid(), {"bot": "IM_ACC", "task": "Price Upload", "user_id": "4520077"}, msg)
    assert a.rule_id == "GENIE_TASK_ACCESS" and a.category == "ACCESS"
    with session_scope() as s:
        assert s.get(Incident, a.id).decision["access"]["needed"] == "IM_ACC – Price Upload"
    tr1 = create_ticket_request(a.run_id, source="user", user_id="4520077")
    created = []

    class FakeJira:
        def create(self, fields):
            created.append(fields)
            return "GACC-1"

    monkeypatch.setattr(jira_int, "JiraClient", FakeJira)
    monkeypatch.setattr(jira_int, "get_settings", lambda: type("S", (), {**{k: getattr(get_settings(), k) for k in (
        "jira_extra_fields", "jira_max_attempts", "jira_project_key", "jira_issue_type")}, "jira_enabled": True})())
    real = get_settings()
    monkeypatch.setattr(access_requests, "get_settings", lambda: type("S", (), {
        "jira_project_key": "GIAT", "jira_issue_type": "Task", "jira_extra_fields": {}, "jira_components": [],
        "jira_epic_key": "GIAT-1", "jira_epic_link_field": "customfield_10008",
        **{k: getattr(real, k) for k in ("jira_labels",)}})())
    assert jira_int.process_request(tr1)["jira_key"] == "GACC-1"
    f = created[0]
    assert f["labels"] == ["GENIE-ACCESS"] and "Access request" in f["summary"] and "4520077" in f["description"]
    assert f["project"] == {"key": "GIAT"} and f["issuetype"] == {"name": "Task"} and f["customfield_10008"] == "GIAT-1"
    assert "[ERROR]" not in f["description"] and "Exception" not in f["description"]  # no logs in the request
    # the same user asks again from another run → no second Jira, "already requested"
    b = process_run(rid(), {"bot": "IM_ACC", "task": "Price Upload", "user_id": "4520077"}, msg)
    tr2 = create_ticket_request(b.run_id, source="user", user_id="4520077")
    with session_scope() as s:
        t2 = s.get(TicketRequest, tr2)
        assert t2.kind == "access" and t2.status == "linked" and t2.jira_key == "GACC-1"
        assert s.get(Incident, b.id).known_issue_id is None
        assert s.get(JiraTicket, "GACC-1").kind == "access"
    assert len(created) == 1
    assert any(x["jira_key"] == "GACC-1" for x in access_requests.listing())
    # Done in Jira → "access granted" to the user, never "please rerun"
    assert access_requests.on_done("GACC-1", "Done") == 1
    with session_scope() as s:
        kinds = [n.kind for n in s.scalars(select(Notification).where(Notification.ref == "GACC-1"))]
        assert "access_closed" in kinds and "ticket_resolved" not in kinds
        assert s.get(Incident, a.id).state == "RESOLVED"


def test_simulator_logs_of_refused_bot_and_task_downloads_offer_request_access():
    bot = log("[INFO] : Genie Wrapper triggered;", "[INFO] : Logged in user : 4520001;", "[INFO] : Bot selected : IM;",
              "[INFO] : Downloading bot IM from the Genie server;",
              "[ERROR] : Genie.Wrapper.BotAccessException: Bot download refused – user is not entitled to bot 'IM' "
              "(403 Forbidden).;", "   at Genie.Wrapper.Downloader.GetBot(String bot) in Downloader.cs:line 58")
    task = log("[INFO] : OPS PROD Bot triggered;", "[INFO] : Task : Price Upload;",
               "[INFO] : Downloading task files for Price Upload;",
               "[ERROR] : Genie.Wrapper.TaskAccessException: Task download refused – user is not entitled to "
               "'Price Upload' (403 Forbidden).;")
    _knowledge()
    a = process_run(rid(), {"bot": "IM", "task": "", "user_id": "4520001", "failure_type": "WRAPPER"}, bot)
    b = process_run(rid(), {"bot": "OPS", "task": "Price Upload", "user_id": "4520001"}, task)
    assert (a.rule_id, b.rule_id) == ("GENIE_BOT_ACCESS", "GENIE_TASK_ACCESS")
    with session_scope() as s:
        assert s.get(Incident, a.id).decision["access"]["needed"] == "the IM bot"
        assert s.get(Incident, b.id).decision["access"]["needed"] == "OPS – Price Upload"


def test_workbench_keeps_no_access_per_task_and_bot(monkeypatch):
    from genie_ai.sim import pc
    from genie_ai.sim import workbench as wb

    monkeypatch.setattr(wb, "catalog", lambda: [{"ref": "IM/MF Task", "bot": "IM", "task": "MF Task"},
                                                {"ref": "IM/NAV", "bot": "IM", "task": "NAV"}])
    e = wb.save_user("4520042", "Tester", ["IM/MF Task", "IM/NAV"], ["IM/NAV", "bot:OTHER", "IM/unknown"])
    assert e["denied"] == ["IM/NAV"]
    u = next(x for x in pc.hello()["users"] if x["user"] == "4520042")
    assert {t["task"]: t["allowed"] for t in u["tasks"]} == {"MF Task": True, "NAV": False}
    wb.save_user("4520042", "Tester", ["IM/MF Task", "IM/NAV"], ["bot:IM"])
    u = next(x for x in pc.hello()["users"] if x["user"] == "4520042")
    assert all(not t["bot_allowed"] for t in u["tasks"])
    wb.remove_user("4520042")
