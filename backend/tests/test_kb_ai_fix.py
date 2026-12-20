"""AI fix suggestion for a knowledge-base article: on click, masked, L2-only until a user's rerun proves it."""

import json

from genie_ai.config import Settings, get_settings
from genie_ai.connectors.llm import ChatReply
from genie_ai.db import Incident, KbDocument, session_scope
from genie_ai.kb import ai_fix, articles
from tests.test_kb_articles import _art, _doc, _imp

GAP = "Nimbus settlement bot stops when the Orion confirmation screen shows an unexpected currency prompt"


def _fake(monkeypatch, prompts):
    from genie_ai import l2_suggest
    from genie_ai.connectors import llm

    base = get_settings()
    st = Settings(llm_provider="openai", llm_base_url="https://ai.example/v1", data_dir=base.data_dir,
                  database_url=base.database_url)
    monkeypatch.setattr(l2_suggest, "get_settings", lambda: st)
    monkeypatch.setattr(ai_fix, "get_settings", lambda: st)

    class FakeChat:
        def __init__(self, *_a, **_k):
            pass

        def complete(self, system, user, *, max_tokens, temperature, json_mode):
            prompts.append(user)
            return ChatReply(json.dumps({
                "enough_evidence": True, "fix": "Add the currency prompt to the bot's known pop-ups for user 90000001",
                "workaround": "Answer the currency prompt with the trade currency, then run the task again",
                "user_message": "A question on the Orion screen stopped the bot.",
                "user_steps": ["Run the task again"], "verification": ["The run passes the confirmation screen"],
                "confidence": 0.55, "based_on": ["AIF-1"]}), 400, 120)

    monkeypatch.setattr(llm, "ChatClient", FakeChat)


def _article(p="AIF"):
    with session_scope() as s:
        imp = _imp(s, f"{p}.csv")
        _doc(s, imp, f"{p}-1", f"{p} - Confirm - Currency prompt stops the bot", f"{p} {GAP}")
        _doc(s, imp, f"{p}-2", f"{p} - Confirm - Currency prompt stops the bot", f"{p} {GAP} again")
    articles.regroup("tester", index=False)
    return _art(f"{p}-1").id


def test_ai_fix_is_suggested_on_click_and_stored(monkeypatch, client):
    aid = _article()
    est = client.post(f"/api/v1/kb/articles/{aid}/ai-fix/estimate").json()
    assert est["tokens"] > 0 and not est["saved"]
    prompts: list[str] = []
    _fake(monkeypatch, prompts)
    r = client.post(f"/api/v1/kb/articles/{aid}/ai-fix", json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert "currency prompt" in out["fix"] and "90000001" not in out["fix"] and out["confidence"] == 0.55
    assert "Orion" in prompts[0] and "AIF-1" in prompts[0]
    client.post(f"/api/v1/kb/articles/{aid}/ai-fix", json={})  # stored: no second call
    assert len(prompts) == 1
    assert client.get(f"/api/v1/kb/articles/{aid}").json()["ai_fix"]["workaround"].startswith("Answer")


def test_ai_solution_stays_l2_only_until_a_real_rerun_proves_it(monkeypatch, client):
    aid = _article("AIP")
    sol = {"kind": "workaround", "text": "Answer the currency prompt, then run the task again", "source": "AI"}
    r = client.post(f"/api/v1/kb/articles/{aid}/publish", json={"solutions": [sol]})
    assert r.status_code == 200, r.text
    d = client.get(f"/api/v1/kb/articles/{aid}").json()
    assert d["status"] == "published" and not d["users_see_solutions"]
    with session_scope() as s:
        card = s.get(KbDocument, s.get(articles.KbArticle, aid).card_doc_id)
        assert card.tier != "A" and "currency prompt" not in (card.resolution or "")
        test_inc = Incident(run_id="aif-t", bot="AIP", signature="aif-t", category="UNKNOWN", state="RESOLVED", source="ai",
                            outcome={"result": "success", "test": True})
        real_inc = Incident(run_id="aif-r", bot="AIP", signature="aif-r", category="UNKNOWN", state="RESOLVED", source="ai",
                            outcome={"result": "success", "trigger": "rerun"})
        s.add_all([test_inc, real_inc])
        s.flush()
        tid, rid_ = test_inc.id, real_inc.id
    bad = client.post(f"/api/v1/kb/articles/{aid}/ai-fix-proven", json={"index": 0, "incident_id": tid})
    assert bad.status_code == 400 and "cannot prove" in bad.text
    ok = client.post(f"/api/v1/kb/articles/{aid}/ai-fix-proven", json={"index": 0, "incident_id": rid_})
    assert ok.status_code == 200, ok.text
    assert client.get(f"/api/v1/kb/articles/{aid}").json()["users_see_solutions"]
    with session_scope() as s:
        card = s.get(KbDocument, s.get(articles.KbArticle, aid).card_doc_id)
        assert "currency prompt" in card.resolution


def test_bulk_asks_only_for_articles_without_a_fix(monkeypatch, client):
    _article("AIB")
    est = client.post("/api/v1/kb/ai-fix-bulk/estimate", json={"limit": 50}).json()
    assert est["will_ask"] >= 1 and est["cost_usd"] > 0
    prompts: list[str] = []
    _fake(monkeypatch, prompts)
    r = client.post("/api/v1/kb/ai-fix-bulk", json={"limit": 50})
    assert r.status_code == 200, r.text
    import time

    for _ in range(100):
        job = client.get(f"/api/v1/jobs/{r.json()['job_id']}").json()
        if job["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    assert job["status"] == "succeeded", job
    out = job["result"]
    assert out["done"] == out["asked"] and len(prompts) == out["asked"]
    assert client.post("/api/v1/kb/ai-fix-bulk/estimate", json={"limit": 50}).json()["will_ask"] == 0
