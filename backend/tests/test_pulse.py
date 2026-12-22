"""Genie Pulse: health checks (never calling GPT/embeddings), incident journey, SLA, AI call record, access."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from genie_ai import ai_log, auth, health, sla
from genie_ai.db import AiCall, AuditLog, HealthSample, JiraTicket, session_scope
from genie_ai.intake.processor import process_run
from tests.test_triage import log, rid

H = {"X-Requested-With": "genie"}
ERR = log("[INFO] : Opening ICON screen;", "[ERROR] : System.NullReferenceException: Object reference not set;",
          "   at Genie.Pulse.Step(Int32 n) in C:\\src\\Pulse.cs:line 7;")


def test_health_checks_never_call_the_models(monkeypatch):
    from genie_ai.triage import llm

    def boom(*a, **k):
        raise AssertionError("health checks must not call the AI")

    monkeypatch.setattr(llm.LlmClient, "diagnose", boom)
    out = health.run_checks(force=True)
    assert set(out) == set(health.CHECKS)
    snap = health.snapshot()
    names = {i["name"]: i for i in snap["components"] + snap["connections"]}
    assert names["masker"]["status"] == "ok"  # the masker self-test masks fake values
    assert names["llm"]["detail"] and names["embeddings"]["status"] in ("ok", "warn", "off", "down")
    assert health.run_checks() == {"skipped": True}  # rate-limited to every 5 minutes
    with session_scope() as s:
        s.execute(delete(HealthSample))


def test_journey_pipeline_and_next_action(client):
    inc_id = process_run(rid(), {"bot": "PulseBot", "task": "Journey", "user_id": "90000001"}, ERR,
                         origin="log_fallback").id
    r = client.get(f"/api/v1/incidents/{inc_id}/journey")
    assert r.status_code == 200, r.text
    j = r.json()
    steps = [p["step"] for p in j["pipeline"]]
    assert steps[:4] == ["intake", "mask", "parse", "safety"] and steps[-1] == "decision"
    assert j["events"][0]["stage"] in ("run", "diagnose") and j["next_action"]["text"]
    assert "90000001" not in str(j["pipeline"])  # masked


def test_ai_call_record_is_masked_purged_and_audited(client):
    cid = ai_log.record(purpose="diagnosis", model="gpt-test", system="sys", prompt="error <ISIN_1>", answer="{}",
                        tokens_in=10, tokens_out=5, run_id="r-pulse")
    assert cid
    lst = client.get("/api/v1/pulse/ai-calls", params={"run_id": "r-pulse"}).json()
    assert lst["total"] == 1 and lst["retention_days"] == 90 and "prompt" not in lst["items"][0]
    one = client.get(f"/api/v1/pulse/ai-calls/{cid}").json()
    assert one["prompt"] == "error <ISIN_1>"
    with session_scope() as s:
        assert s.scalar(select(AuditLog).where(AuditLog.action == "ai_call.viewed", AuditLog.entity_id == str(cid)))
        s.get(AiCall, cid).at = datetime.now(UTC) - timedelta(days=91)
    assert ai_log.purge() >= 1
    assert client.get(f"/api/v1/pulse/ai-calls/{cid}").status_code == 404


def test_sla_pickup_and_business_day():
    tg = sla.targets()
    assert tg["pickup_hours"] == 2 and tg["update_business_days"] == 1
    fri = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)  # Friday → due Monday 15:00
    assert sla.add_business_days(fri, 1) == datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    sat = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)  # Saturday → clock starts Monday 00:00 → due Tuesday 00:00
    assert sla.add_business_days(sat, 1) == datetime(2026, 12, 14, 18, 30, tzinfo=UTC)  # Tue 00:00 IST: weekend → Mon 00:00 IST + 1 day
    t = JiraTicket(key="PUL-1", created_at=fri, status_category="new", status="To Do")
    now = fri + timedelta(hours=3)
    e = sla.evaluate(t, tg, now)
    assert e["pickup"]["state"] == "breached" and e["update"]["state"] == "on_track"
    t.picked_at = fri + timedelta(hours=1)
    assert sla.evaluate(t, tg, now)["pickup"]["state"] == "met"
    t2 = JiraTicket(key="PUL-2", created_at=now - timedelta(minutes=100), status_category="new")
    assert sla.evaluate(t2, tg, now)["pickup"]["state"] == "at_risk"  # 100/120 min ≥ 75 %


def test_sla_targets_manager_change_and_validation(client):
    r = client.put("/api/v1/pulse/sla/targets", json={"pickup_hours": 4}, headers=H)
    assert r.status_code == 200 and r.json()["pickup_hours"] == 4
    assert client.put("/api/v1/pulse/sla/targets", json={"pickup_hours": 500}, headers=H).status_code == 400
    client.put("/api/v1/pulse/sla/targets", json={"pickup_hours": 2}, headers=H)
    assert sla.targets()["pickup_hours"] == 2


def test_overview_platform_and_access(client):
    from genie_ai.db import DependencyIncident

    with session_scope() as s:  # an open outage must not break the Command Centre
        s.add(DependencyIncident(dependency_id="PRICING_API", state="OPEN", source="correlation", affected_runs=4))
    ov = client.get("/api/v1/pulse/overview").json()
    assert {"kpis", "safety", "health", "answered_by_24h"} <= set(ov)
    cc = client.get("/api/v1/pulse/command-centre").json()
    assert {"kpis", "trend", "actions", "opportunities", "pipeline", "outputs", "sla", "ai", "learnings"} <= set(cc)
    assert len(cc["kpis"]) == 6 and len(cc["trend"]) == 7
    assert any(p["key"] == "guard" and p["status"] == "planned" for p in cc["pipeline"])
    assert any("looks down" in x["text"] and "PRICING_API" not in x["text"] for x in cc["actions"])
    with session_scope() as s:
        for d in s.scalars(select(DependencyIncident).where(DependencyIncident.dependency_id == "PRICING_API")):
            d.state = "RECOVERED"
    pf = client.get("/api/v1/pulse/platform").json()
    assert {p["purpose"] for p in pf["prompts"]} >= {"diagnosis", "l2_suggestion", "kb_extract"}
    assert not any(isinstance(x["value"], str) and "secret" in x["value"].lower() for x in pf["settings"])
    for path in ("/pulse/health", "/pulse/overview", "/pulse/command-centre", "/incidents/5/journey"):
        assert auth.allowed("viewer", "GET", path)
    for path in ("/pulse/sla", "/pulse/reruns", "/pulse/metrics"):
        assert auth.allowed("admin", "GET", path) and not auth.allowed("viewer", "GET", path)
    for path in ("/pulse/ai-calls", "/pulse/ai-calls/3", "/pulse/platform"):
        assert not auth.allowed("admin", "GET", path) and auth.allowed("manager", "GET", path)
    assert not auth.allowed("admin", "PUT", "/pulse/sla/targets")
    for path in ("/pulse/sla", "/pulse/reruns", "/pulse/metrics", "/pulse/health"):
        assert client.get(f"/api/v1{path}").status_code == 200, path
