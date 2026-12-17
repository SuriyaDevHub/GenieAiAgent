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


def test_users_are_never_asked_to_report_or_send_details(client):
    """Genie Pulse already has the log and tells Genie support itself – an AI answer that asks the user to report the
    problem or send details loses those steps; a bot fault gets the standard 'nothing to do / don't rerun' steps."""
    from genie_ai import plain_language
    from genie_ai.triage.engine import DEFAULT_STEPS, Decision, TriageEngine

    r = plain_language.check("The bot stopped.", ["Report this issue to the Genie Bot support team.",
                                                  "Provide details of the input and steps leading to the failure."])
    assert [h["kind"] for h in r["hints"]].count("ask") == 2
    assert plain_language.check("", ["Close the file in Excel and rerun the task",
                                     "Ask your manager for access"])["ok"]

    d = Decision(category="BOT_DEFECT", source="ai", title="Bot stopped",
                 message="The bot stopped while processing Bloomberg data. Please contact support.",
                 user_steps=["Report this issue to the Genie Bot support team.",
                             "Provide details of the input and steps leading to the failure.",
                             "Wait for a fix before rerunning the bot."])
    TriageEngine._plain(None, d, None)  # type: ignore[arg-type]
    assert d.message == "The bot stopped while processing Bloomberg data."
    assert d.user_steps == DEFAULT_STEPS["BOT_DEFECT"]
    assert any("3 step(s) removed" in n for n in d.notes)

    d = Decision(category="DATA", source="ai", title="Input", message="A value in the input file is missing.",
                 user_steps=["Fill in the missing price in the input file", "Send the corrected file to support",
                             "Rerun the task"])
    TriageEngine._plain(None, d, None)  # type: ignore[arg-type]
    assert d.user_steps == ["Fill in the missing price in the input file", "Rerun the task"]

    nxt = plain_language.next_text(category="BOT_DEFECT", source="ai", rerun_safe=False, write_step=False, ticket=True)
    assert "optional" in nxt and "email" in nxt
