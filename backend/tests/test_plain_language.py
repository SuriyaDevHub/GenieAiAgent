"""Business-friendly L1 resolution: free check, built-in texts, KB user text, AI rewrite on click."""

import json

from genie_ai.config import Settings, get_settings
from genie_ai.contracts import ChatReply


def test_every_built_in_text_is_plain(client):
    r = client.get("/api/v1/plain-language/review")
    assert r.status_code == 200, r.text
    bad = [(i["id"], [h["hint"] for h in i["check"]["hints"]]) for i in r.json()["items"] if not i["check"]["ok"]]
    assert bad == []


def test_check_and_allowed_words(client):
    r = client.post("/api/v1/plain-language/check", json={"message": "The ICON API threw an exception", "steps": []})
    words = {h["word"] for h in r.json()["hints"]}
    assert {"api", "exception"} <= words and "icon" not in words
    client.post("/api/v1/plain-language/config", json={"allowed": ["ICON", "Excel", "API"]})
    words = {h["word"] for h in client.post("/api/v1/plain-language/check",
                                            json={"message": "The ICON API threw an exception"}).json()["hints"]}
    assert "api" not in words and "exception" in words
    client.post("/api/v1/plain-language/config", json={"allowed": ["ICON", "Excel"]})


def test_ai_rewrite_only_on_click_and_checked(monkeypatch, client):
    from genie_ai import l2_suggest
    from genie_ai.connectors import llm

    base = get_settings()
    monkeypatch.setattr(l2_suggest, "get_settings", lambda: Settings(
        llm_provider="openai", llm_base_url="https://ai.example/v1", data_dir=base.data_dir, database_url=base.database_url))
    calls: list[str] = []

    class FakeChat:
        def __init__(self, *_a, **_k):
            pass

        def complete(self, system, user, *, max_tokens, temperature, json_mode):
            calls.append(user)
            return ChatReply(json.dumps({"message": "ICON did not respond, so the bot stopped.",
                                         "steps": ["Wait about 15 minutes", "Rerun the task"]}), 120, 30)

    monkeypatch.setattr(llm, "ChatClient", FakeChat)
    r = client.post("/api/v1/plain-language/rewrite",
                    json={"text": "HTTP 503 from ICON API for user 90000001 – restarted the app pool", "category": "EXTERNAL_DEPENDENCY"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["check"]["ok"] and out["steps"] == ["Wait about 15 minutes", "Rerun the task"]
    assert len(calls) == 1 and "90000001" not in calls[0]  # masked before it left


def test_kb_user_text_must_be_plain():
    import pytest

    from genie_ai.kb.service import KbError, clean_user_text

    assert clean_user_text("Excel was open, so the bot could not read the file.", ["Close Excel", "Rerun the task"]) \
        == {"message": "Excel was open, so the bot could not read the file.", "steps": ["Close Excel", "Rerun the task"]}
    with pytest.raises(KbError, match="too technical"):
        clean_user_text("COM exception in interop", ["Restart the server"])
    assert clean_user_text(None, None) is None
