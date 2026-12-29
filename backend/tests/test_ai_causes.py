"""AI possible root causes: one combined call with the fix, L2 accepts one as "suspected", never confirmed by the AI;
incident suggestions carry ranked causes too."""

import json

from genie_ai.connectors.llm import ChatReply
from genie_ai.kb import ai_fix, articles
from tests.test_kb_ai_fix import _article, _fake

CAUSES = [{"cause": "The Orion screen shows a new currency prompt the bot does not know", "confidence": 0.7,
           "evidence": ["AIC-1: unexpected currency prompt"], "how_to_confirm": "Open Orion and check for the prompt"},
          {"cause": "Wrong currency set up for user 90000001", "confidence": 0.3, "evidence": [], "how_to_confirm": ""}]


def _with_causes(monkeypatch, prompts, causes=CAUSES):
    from genie_ai.connectors import llm

    _fake(monkeypatch, prompts)

    class Chat:
        def __init__(self, *_a, **_k):
            pass

        def complete(self, system, user, *, max_tokens, temperature, json_mode):
            prompts.append(user)
            return ChatReply(json.dumps({"possible_causes": causes, "enough_evidence_for_cause": bool(causes),
                                         "enough_evidence": True, "fix": "Add the prompt to the known pop-ups",
                                         "workaround": "", "user_message": "", "user_steps": [], "verification": [],
                                         "confidence": 0.6, "based_on": ["AIC-1"]}), 500, 150)

    monkeypatch.setattr(llm, "ChatClient", Chat)


def test_causes_ranked_masked_used_as_suspected_and_ready(monkeypatch, client):
    aid = _article("AIC")
    prompts: list[str] = []
    _with_causes(monkeypatch, prompts)
    out = client.post(f"/api/v1/kb/articles/{aid}/ai-fix", json={}).json()
    assert '"needs"' in prompts[0] and "cause" in prompts[0]
    c = out["possible_causes"]
    assert len(c) == 2 and c[0]["confidence"] == 0.7 and "90000001" not in c[1]["cause"]
    assert out["asked_for"] == ["cause", "fix"]
    q = articles.queue(bot="AIC")
    assert next(r for r in q["items"] if r["id"] == aid)["ai_cause"]
    assert articles.detail(aid)["bucket"] != "ready"  # an AI cause alone never makes it ready
    r = client.post(f"/api/v1/kb/articles/{aid}/ai-cause/use", json={"index": 0})
    assert r.status_code == 200, r.text
    d = articles.detail(aid)
    assert d["root_cause"].startswith("The Orion screen") and d["rca_status"] == "unconfirmed"
    # with a fix from L2 and 2 tickets, an accepted (suspected) cause is enough for Ready
    articles.save(aid, "l2", {"solutions": [{"kind": "fix", "text": "Add the prompt to the known pop-ups", "source": "L2"}]})
    assert articles.detail(aid)["bucket"] == "ready"
    assert articles.overview()["ai_causes"]["accepted"] == 1


def test_no_evidence_means_no_cause_and_dismiss(monkeypatch, client):
    aid = _article("AID")
    _with_causes(monkeypatch, [], causes=[])
    out = ai_fix.suggest(aid, "l2")
    assert out["possible_causes"] == [] and not out["enough_evidence_for_cause"]
    aid2 = _article("AIE")
    _with_causes(monkeypatch, [])
    ai_fix.suggest(aid2, "l2")
    client.post(f"/api/v1/kb/articles/{aid2}/ai-cause/dismiss")
    assert not next(r for r in articles.queue(bot="AIE")["items"] if r["id"] == aid2)["ai_cause"]
    assert client.post(f"/api/v1/kb/articles/{aid2}/ai-cause/use", json={"index": 5}).status_code == 400


def test_incident_suggestion_keeps_ranked_causes():
    from genie_ai import l2_suggest

    raw = json.dumps({"likely_root_cause": "File locked", "workaround": "", "permanent_fix": "", "checks": [],
                      "confidence": 0.5, "based_on": [],
                      "possible_causes": [{"cause": "Second", "confidence": 0.2}, {"cause": "File locked by Excel",
                                          "confidence": 0.8, "evidence": ["IOException in log"]}, {"bad": 1}]})
    out = l2_suggest._suggestion(raw, 10, 10, 0.0)
    assert [c["cause"] for c in out["possible_causes"]] == ["File locked by Excel", "Second"]


def test_one_off_estimate_covers_all_with_daily_share(client):
    from genie_ai.db import BotTask, session_scope
    from tests.test_kb_articles import _doc, _imp

    with session_scope() as s:
        s.add(BotTask(bot="OOF", task="Run"))
        imp = _imp(s, "oof.csv")
        for n, txt in enumerate(("Printer queue stuck overnight", "Ledger export column order changed",
                                 "Robot cannot find the approvals tab")):
            _doc(s, imp, f"OOF-{n}", f"OOF - Run - {txt}", f"{txt} on the OOF run number {n}")
    articles.regroup("t", index=False)
    r = client.post("/api/v1/kb/drafts/estimate", json={"bot": "OOF", "bucket": "oneoff"}).json()
    assert r["will_ask"] == 3 and r["cost_usd"] > 0 and r["per_article_usd"] > 0
    assert r["daily_share_tokens"] > 0 and r["fits_today"] <= 3 and r["days_needed"] >= 1


def test_ai_share_for_l2_advice_is_a_pilot_control(client):
    from genie_ai import l2_suggest, pilot

    assert client.get("/api/v1/pilot/controls").json()["values"]["ai_l2_share"] == 20
    assert l2_suggest.cap_share() == 0.2
    for bad in (2, 90, True, "50"):
        assert client.put("/api/v1/pilot/controls/ai_l2_share", json={"value": bad}).status_code == 400
    r = client.put("/api/v1/pilot/controls/ai_l2_share", json={"value": 60})
    assert r.status_code == 200 and r.json()["values"]["ai_l2_share"] == 60
    assert l2_suggest.cap_share() == 0.6
    est = client.post("/api/v1/kb/drafts/estimate", json={"bucket": "oneoff"}).json()
    from genie_ai.config import get_settings
    assert est["daily_share_tokens"] == int(get_settings().llm_daily_token_cap * 0.6)
    pilot.set_control("ai_l2_share", 20, "test")


def test_use_as_draft_fills_the_cause_and_records_it_on_save(monkeypatch, client):
    aid = _article("AIG")
    _with_causes(monkeypatch, [])
    ai_fix.suggest(aid, "l2")
    top = articles.detail(aid)["ai_fix"]["possible_causes"][0]["cause"]
    r = client.put(f"/api/v1/kb/articles/{aid}", json={"root_cause": top, "rca_status": "unconfirmed", "ai_cause_used": 0})
    assert r.status_code == 200, r.text
    d = articles.detail(aid)
    assert d["root_cause"] == top and d["rca_status"] == "unconfirmed"
    assert d["ai_fix"]["cause_used_at"] and d["ai_fix"]["possible_causes"][0]["used"]
    assert articles.overview()["ai_causes"]["accepted"] >= 1


def test_saved_one_offs_publish_together_and_undo(client):
    from genie_ai.db import BotTask, session_scope
    from tests.test_kb_articles import _doc, _imp

    with session_scope() as s:
        s.add(BotTask(bot="OPB", task="Run"))
        imp = _imp(s, "opb.csv")
        for n, txt in enumerate(("Printer queue stuck overnight", "Ledger export column order changed",
                                 "Robot cannot find the approvals tab")):
            _doc(s, imp, f"OPB-{n}", f"OPB - Run - {txt}", f"{txt} on the OPB run number {n}")
    articles.regroup("t", index=False)
    items = articles.queue(bot="OPB", bucket_="oneoff")["items"]
    assert len(items) == 3 and not any(x["saved"] for x in items)
    a1, a2, a3 = (x["id"] for x in items)
    fix = [{"kind": "workaround", "text": "Restart the print spooler, then run the task again", "source": "L2"}]
    articles.save(a1, "l2", {"solutions": fix, "root_cause": "Spooler hangs"})
    articles.save(a2, "l2", {"solutions": fix})
    articles.save(a3, "l2", {"root_cause": "No fix known yet"})  # saved but no fix: not publishable
    rows = {x["id"]: x for x in articles.queue(bot="OPB", bucket_="oneoff")["items"]}
    assert rows[a1]["saved"] and rows[a1]["quality"]["can_approve"] and not rows[a3]["quality"]["can_approve"]
    r = client.post("/api/v1/kb/articles/publish-many", json={"ids": [a1, a2, a3]}).json()
    assert r["published"] == 2 and r["skipped"] == [a3]
    assert articles.detail(a1)["status"] == "published"
    client.post(f"/api/v1/kb/publish-batches/{r['batch']}/undo")
    assert articles.detail(a1)["status"] == "review"
