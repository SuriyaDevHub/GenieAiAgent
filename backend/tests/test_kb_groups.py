"""Description layouts and the AI suggestion for L2 (grouping: see test_kb_articles.py)."""

import json

from genie_ai.config import Settings, get_settings
from genie_ai.contracts import ChatReply
from genie_ai.kb.description_sections import normalize_layout, split_sections
from genie_ai.kb.preprocess import clean_jira_markup


def _sections(raw: str):
    return split_sections(clean_jira_markup(normalize_layout(raw)))


def test_description_layouts_are_read():
    plain = "Error Description: Bot stopped on login\nRoot Cause: Password expired\nResolution: Reset the password"
    table = "||Issue Description||Root Cause||Workaround||\n|Bot stopped on login|Password expired|Run it manually|"
    rows = "|*Problem Statement*|Bot stopped on login|\n|*RCA*|Password expired|\n|*Fix*|Reset the password|"
    bold = "*Issue Description* Bot stopped on login\n*Root cause* Password expired\n*Solution* Reset the password"
    for raw in (plain, rows, bold):
        s = _sections(raw)
        assert "Bot stopped on login" in s.problem and "Password expired" in s.cause, raw
        assert "Reset the password" in s.resolution, raw
    t = _sections(table)
    assert "Bot stopped on login" in t.problem and "Password expired" in t.cause
    assert "Run it manually" in t.workaround and t.resolution  # a workaround counts as a fix when nothing else is there


def test_l2_suggestion_is_masked_advice(monkeypatch, client):
    from genie_ai import l2_suggest
    from genie_ai.connectors import llm
    from genie_ai.intake.processor import process_run
    from tests.test_triage import GOOD, _llm_engine, log, rid

    inc = process_run(rid(), {"bot": "BOT_L2S"}, log("[ERROR] : System.IndexOutOfRangeException: Index was outside;",
                                                     "   at Genie.Bot.Alloc.Split() in C:\\src\\Alloc.cs:line 9;"),
                      engine=_llm_engine(GOOD))
    base = get_settings()
    monkeypatch.setattr(l2_suggest, "get_settings", lambda: Settings(
        llm_provider="openai", llm_base_url="https://ai.example/v1", data_dir=base.data_dir, database_url=base.database_url))
    prompts: list[str] = []

    class FakeChat:
        def __init__(self, *_a, **_k):
            pass

        def complete(self, system, user, *, max_tokens, temperature, json_mode):
            prompts.append(user)
            return ChatReply(json.dumps({"likely_root_cause": "Empty allocation list for user 90000001",
                                         "workaround": "Rerun after adding one allocation line",
                                         "permanent_fix": "Guard Alloc.Split against an empty list",
                                         "checks": ["Input file has allocations"], "confidence": 0.6,
                                         "based_on": []}), 300, 60)

    monkeypatch.setattr(llm, "ChatClient", FakeChat)
    r = client.post(f"/api/v1/incidents/{inc.id}/l2-suggestion")
    assert r.status_code == 200, r.text
    sug = r.json()
    assert "Guard Alloc.Split" in sug["permanent_fix"] and "90000001" not in sug["likely_root_cause"]
    assert "IndexOutOfRangeException" in prompts[0]
    detail = client.get(f"/api/v1/incidents/{inc.id}").json()
    assert detail["decision"]["l2_suggestion"]["workaround"].startswith("Rerun")
    # stored: asking again without force does not call the AI
    client.post(f"/api/v1/incidents/{inc.id}/l2-suggestion")
    assert len(prompts) == 1
    # console only: the Jira ticket carries no AI analysis
    preview = client.get(f"/api/v1/incidents/{inc.id}/ticket-preview").json()
    assert "AI suggestion" not in preview["description"] and "AI-RCA" not in preview["description"]


def test_no_ai_suggestion_for_a_data_warning(monkeypatch, client):
    """Data warnings are evidence for L2 (the run carried on): the AI is never asked about them."""
    from genie_ai import code_findings, l2_suggest
    from genie_ai.connectors import llm
    from genie_ai.intake.log_outcome import classify
    from tests.test_triage import log, rid

    o = classify(log("[WARNING] [DATA] Duplicate ISINs present: 3;", "[INFO] : Bot Run Completed;").decode(), data_keywords=[])
    code_findings.record("BOT_DWS", "Bonds", "90000001", rid(), o.data_warnings, kind="data")
    fid = code_findings.listing(kind="data", bot="BOT_DWS")["items"][0]["id"]
    base = get_settings()
    monkeypatch.setattr(l2_suggest, "get_settings", lambda: Settings(
        llm_provider="openai", llm_base_url="https://ai.example/v1", data_dir=base.data_dir, database_url=base.database_url))

    class FakeChat:
        def __init__(self, *_a, **_k):
            raise AssertionError("the AI must not be called for a data warning")

    monkeypatch.setattr(llm, "ChatClient", FakeChat)
    r = client.post(f"/api/v1/code-findings/{fid}/ai-suggestion")
    assert r.status_code == 409 and "evidence for L2" in r.json()["detail"]

