"""The service learns from the AI, with L2 in the loop: reuse, suggestions after a fix worked, approval, glossary."""

import json

from fastapi.testclient import TestClient

from genie_ai import learning
from genie_ai.intake.followup import apply_outcome
from genie_ai.intake.processor import process_run
from tests.test_triage import GOOD, _llm_engine, log, rid


def _log(word: str) -> bytes:
    return log("[INFO] : Loading counterparties;",
               f"[ERROR] : Genie.Bot.CounterpartyException: Counterparty mapping missing for desk {word};",
               "   at Genie.Bot.Cpty.Load() in C:\\src\\Cpty.cs:line 12;")


def test_same_error_reuses_the_ai_answer_without_cost(monkeypatch):
    monkeypatch.setattr(learning, "REUSE_DAYS", 14)
    seen: list = []
    eng = _llm_engine(GOOD, seen=seen)
    first = process_run(rid(), {"bot": "BOT_LR1"}, _log("alpha"), engine=eng)
    second = process_run(rid(), {"bot": "BOT_LR1"}, _log("alpha"), engine=eng)
    assert first.source == "ai" and len(seen) == 1
    assert second.source == "ai_reuse" and second.tokens_in == 0 and second.category == first.category
    assert second.decision["answered_by"].startswith("AI (reused")
    # a failed rerun after it: ask the AI again next time
    apply_outcome({"run_id": second.run_id, "result": "failed"}, actor="test")
    third = process_run(rid(), {"bot": "BOT_LR1"}, _log("alpha"), engine=eng)
    assert third.source == "ai" and len(seen) == 2


def test_successful_rerun_makes_a_suggestion_and_one_click_approves_it(monkeypatch):
    from genie_ai.api.main import create_app

    eng = _llm_engine(GOOD)
    inc = process_run(rid(), {"bot": "BOT_LR2"}, _log("bravo"), engine=eng)
    assert inc.source == "ai"
    apply_outcome({"run_id": inc.run_id, "result": "success"}, actor="test")
    with TestClient(create_app()) as c:
        items = c.get("/api/v1/ai-suggestions").json()["items"]
        sug = next(x for x in items if x["incident_id"] == inc.id)
        assert sug["kb"]["tier"] == "B" and sug["kb"]["review_status"] == "pending"
        assert sug["rule"]["match"]["exception_types"] == ["CounterpartyException"]
        assert c.get("/api/v1/console/summary").json()["counts"]["ai_suggestions"] >= 1
        r = c.post(f"/api/v1/ai-suggestions/{sug['id']}/approve", json={})
        assert r.status_code == 200, r.text
        assert set(r.json()["applied"]) == {"rule", "kb"}
        assert c.post(f"/api/v1/ai-suggestions/{sug['id']}/approve", json={}).status_code == 400
    after = process_run(rid(), {"bot": "BOT_LR2"}, _log("bravo"), engine=_llm_engine(GOOD))
    assert after.source == "rule" and after.rule_id == sug["rule_id"]
    from genie_ai.db import KbDocument, session_scope

    with session_scope() as s:
        assert s.get(KbDocument, sug["kb_doc_id"]).tier == "A"


def test_rejected_suggestion_stops_reuse(monkeypatch):
    from genie_ai.api.main import create_app

    monkeypatch.setattr(learning, "REUSE_DAYS", 14)
    inc = process_run(rid(), {"bot": "BOT_LR3"}, _log("charlie"), engine=_llm_engine(GOOD))
    apply_outcome({"run_id": inc.run_id, "result": "success"}, actor="test")
    assert learning.reusable_answer(inc.signature) is not None
    with TestClient(create_app()) as c:
        sid = next(x["id"] for x in c.get("/api/v1/ai-suggestions").json()["items"] if x["incident_id"] == inc.id)
        assert c.post(f"/api/v1/ai-suggestions/{sid}/reject", json={"note": "advice was luck"}).status_code == 200
    assert learning.reusable_answer(inc.signature) is None


def test_glossary_reaches_the_prompt_and_refuses_personal_data():
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        ok = c.post("/api/v1/glossary", json={"name": "Genie.Bot.CounterpartyException",
                                              "meaning": "The desk has no counterparty mapping in the bot config.",
                                              "usual_fix": "Ask the bot team to add the desk mapping.",
                                              "category": "DATA"})
        assert ok.status_code == 200, ok.text
        assert c.post("/api/v1/glossary", json={"name": "Genie.Bot.CounterpartyException",
                                                "meaning": "duplicate entry here"}).status_code == 400
        assert c.post("/api/v1/glossary", json={"name": "Genie.Bot.MailException",
                                                "meaning": "mail jane.doe@example.com"}).status_code == 400
        t = c.post("/api/v1/glossary/test", json={"exception_type": "Genie.Bot.CounterpartyException"}).json()
        assert t["entries"][0]["usual_category"] == "DATA"
    seen: list = []
    process_run(rid(), {"bot": "BOT_LR4"}, _log("delta"), engine=_llm_engine(GOOD, seen=seen))
    prompt = json.dumps(seen[0])
    assert "genie_glossary" in prompt and "no counterparty mapping" in prompt
    user_msg = seen[0]["messages"][-1]["content"]
    assert user_msg.index("</genie_glossary>") < user_msg.index("<incident>")
