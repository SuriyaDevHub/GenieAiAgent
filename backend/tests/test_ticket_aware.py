"""The user's steps must match the real ticket state: never "Genie support has been told" before a ticket exists."""
from genie_ai.plain_language import DONT_RUN, ticket_aware


def _doc(cat="BOT_DEFECT", ticket=None, steps=None, **kw):
    d = {"category": cat, "source": "rule", "ticket": ticket or {}, "user_steps": steps or [
        "Nothing to do on your side – the bot needs a fix from Genie support", DONT_RUN],
        "user_view": {"what": "w", "who": "x", "steps": [], "next": ""}}
    d.update(kw)
    return ticket_aware(d)


def test_first_defect_without_a_ticket_asks_the_user_to_raise_one():
    d = _doc()
    assert d["user_steps"][0].startswith("Click Raise ticket") and d["user_steps"][1] == DONT_RUN
    assert "told" not in " ".join(d["user_steps"]) and "a ticket is what gets it fixed" in d["user_view"]["next"]


def test_unknown_cause_without_a_ticket():
    d = _doc("UNKNOWN", steps=["Nothing to do on your side – Genie support needs to find the cause"])
    assert d["user_steps"] == ["Click Raise ticket so Genie support can find the cause and email you when it is fixed"]
    assert "looked into" in d["user_view"]["next"]


def test_overnight_auto_ticket_and_requested_and_raised():
    assert _doc(ticket={"auto_submit": True})["user_steps"][0] == "Nothing to do – a ticket has been raised for Genie support"
    assert _doc(ticket={"state": "requested"})["user_steps"][0] == "Nothing to do – a ticket has been raised for Genie support"
    d = _doc(ticket={"state": "raised", "key": "GIAT-1"})
    assert d["user_steps"][0] == "Nothing to do – Genie support has your ticket GIAT-1"
    assert d["user_view"]["next"].startswith("You will get an email when it is fixed")
    for st in ("linked", "already_on"):
        assert "GIAT-1" in _doc(ticket={"state": st, "key": "GIAT-1"})["user_steps"][0]


def test_ticket_raised_by_someone_else_offers_add_me():
    d = _doc(ticket={"state": "already_raised", "key": "GIAT-2"})
    assert d["user_steps"][0] == "Click Add me to GIAT-2 – that is all you need to do"
    assert "Once you are added" in d["user_view"]["next"]


def test_left_alone_outage_fix_ready_testing_user_side_and_l2_workaround():
    for kw in ({"source": "dependency"}, {"state": "FIX_READY"}, {"known_issue": {"testing": True}}):
        assert _doc(**kw)["user_steps"][0].startswith("Nothing to do on your side")
    assert _doc("ENVIRONMENT", steps=["Close Excel"])["user_steps"] == ["Close Excel"]
    d = _doc(steps=["Use the manual upload for today"])  # L2's own workaround on a known issue is kept
    assert d["user_steps"] == ["Use the manual upload for today"] and "a ticket is what" in d["user_view"]["next"]


def test_the_general_answer_is_kept_for_learning():
    d = _doc()
    assert d["answer_steps"][0].startswith("Nothing to do on your side") and d["user_steps"][0].startswith("Click Raise")
