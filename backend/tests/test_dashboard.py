"""Dashboard: POC success measures, trend, tickets kept out, repeat errors; leak-gate fallback."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from genie_ai.db import Incident, session_scope
from genie_ai.intake.followup import apply_outcome, create_ticket_request
from genie_ai.intake.processor import process_run
from genie_ai.masking.masker import LeakBlocked
from tests.test_triage import GOOD, HTTP_503, NULL_REF, SAMPLE, _llm_engine, rid


def test_prompt_blocked_by_leak_gate_still_answers_user():
    engine = _llm_engine(GOOD)

    def boom(_text):
        raise LeakBlocked(["EMAIL"])

    engine.llm.gate.check = boom
    inc = process_run(rid(), {"bot": "BOT_LEAK"}, NULL_REF, engine=engine)
    assert inc.category == "UNKNOWN" and inc.decision["ticket"]["recommended"]
    assert any("leak gate blocked the AI call" in n for n in inc.evidence["notes"])
    assert inc.tokens_in == 0


def test_dashboard_measures_and_lists():
    from genie_ai.api.main import create_app

    bot = "BOT_DASH"
    ended = (datetime.now(UTC) - timedelta(seconds=20)).isoformat()
    a = process_run(rid(), {"bot": bot, "user_id": "d1", "ended_at": ended}, SAMPLE, origin="guard")
    process_run(rid(), {"bot": bot, "user_id": "d2", "ended_at": ended}, SAMPLE, origin="guard")
    out = process_run(rid(), {"bot": bot, "user_id": "d3"}, HTTP_503, origin="guard")
    unk = process_run(rid(), {"bot": bot, "user_id": "d4"}, NULL_REF, origin="guard")
    create_ticket_request(unk.run_id, source="user", user_id="d4")
    create_ticket_request(out.run_id, source="user", user_id="d3")  # an outage that still became a ticket
    apply_outcome({"run_id": a.run_id, "result": "success"})
    with session_scope() as s:
        s.get(Incident, a.id).review_verdict = "correct"
        s.get(Incident, unk.id).review_verdict = "wrong"
        s.get(Incident, unk.id).corrected_category = "DATA"
    with TestClient(create_app()) as c:
        d = c.get("/api/v1/dashboard?days=7").json()
        m = {x["id"]: x for x in d["measures"]}
        assert set(m) == {"answered", "accuracy", "not_ticketed", "latency", "cost", "leaks"}
        assert m["accuracy"]["n"] >= 2 and m["accuracy"]["status"] in ("met", "missed")
        assert m["latency"]["value"] is not None and m["latency"]["value"] >= 19 and m["latency"]["status"] == "met"
        assert m["leaks"]["display"] == "0"
        assert d["tickets"]["requested"] >= 2 and d["fix"]["success"] >= 1
        today = datetime.now(UTC).date().isoformat()
        assert d["daily"][-1]["date"] == today and sum(v for k, v in d["daily"][-1].items() if k != "date") >= 4
        rec = next(r for r in d["recurring"] if r["bot"] == bot)
        assert rec["count"] >= 2 and rec["users"] >= 2
        assert c.get("/api/v1/dashboard?days=7&include_replays=true").json()["total"] >= d["total"]


def test_console_summary_counts_without_user_data():
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        r = c.get("/api/v1/console/summary").json()
    assert set(r["kpis"]) == {"open", "needs_triage", "in_progress", "resolved_24h", "avg_hours_to_resolve"}
    assert {h["name"] for h in r["health"]} >= {"Knowledge base", "AI", "Jira", "Systems"}
    assert "user" not in str(r).lower()
