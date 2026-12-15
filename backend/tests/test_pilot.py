"""W6: shadow mode, kill switches, readiness and sign-offs, daily report, CSV export."""

import csv
import io
import json

import pytest
from fastapi.testclient import TestClient

from genie_ai import pilot
from genie_ai.config import get_settings
from genie_ai.connectors.storage import get_store
from genie_ai.db import Notification, session_scope
from genie_ai.intake.processor import process_run
from genie_ai.notify import outbox
from tests.test_triage import GOOD, NULL_REF, SAMPLE, _llm_engine, rid


@pytest.fixture(autouse=True)
def _restore_controls():
    yield
    for k, v in pilot.defaults().items():
        pilot.set_control(k, v, "test")


def test_shadow_mode_diagnoses_but_tells_genieguard_and_users_nothing(monkeypatch):
    pilot.set_control("pilot_mode", "shadow", "ps.lead")
    store = get_store(get_settings())
    assert json.loads(store.get("status/dependencies.json"))["pilot_mode"] == "shadow"
    run_id = rid()
    inc = process_run(run_id, {"bot": "BOT_SH", "user_id": "u1"}, SAMPLE, origin="guard")
    assert inc.category == "ENVIRONMENT"  # still diagnosed – Prod Support compares this with what L2 did
    assert json.loads(store.get(f"incidents/status/{run_id}.json"))["shadow"] is True
    monkeypatch.setenv("GENIE_ENV", "prod")  # shadow mode holds user mail back in the pilot / PROD
    monkeypatch.setenv("GENIE_AUTH_MODE", "trusted_header")
    monkeypatch.setenv("GENIE_DATABASE_URL", get_settings().database_url)
    get_settings.cache_clear()
    nid = outbox.enqueue("t", f"t:{rid()}", ["user:u1", "prod_support"], "s", "<p>x</p>")
    outbox.dispatch()
    with session_scope() as s:
        n = s.get(Notification, nid)
        assert n.status != "sent" and "shadow mode" in n.error and "user:u1" not in n.recipients
    monkeypatch.undo()
    get_settings.cache_clear()


def test_kill_switches_stop_auto_rerun_and_ai():
    pilot.set_control("auto_rerun", False, "ps.lead")
    inc = process_run(rid(), {"bot": "BOT_KS", "mode": "unattended"}, SAMPLE)
    assert inc.decision["rerun"]["mode"] != "auto" and inc.decision["kill_switch"]["auto_rerun"] is False
    pilot.set_control("ai_enabled", False, "ps.lead")
    seen: list = []
    inc = process_run(rid(), {"bot": "BOT_KS2"}, NULL_REF, engine=_llm_engine(GOOD, seen=seen))
    assert seen == [] and inc.source == "none"


def test_pilot_api_controls_readiness_signoffs_report_csv():
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        assert c.put("/api/v1/pilot/controls/pilot_mode", json={"value": "maybe"}).status_code == 400
        assert c.put("/api/v1/pilot/controls/nope", json={"value": True}).status_code == 404
        v = c.put("/api/v1/pilot/controls/pilot_mode", json={"value": "shadow"}).json()["values"]
        assert v["pilot_mode"] == "shadow" and c.get("/api/v1/meta").json()["pilot_mode"] == "shadow"

        r = c.get("/api/v1/pilot/readiness").json()
        labels = {x["label"] for x in r["checks"]}
        assert "Rules loaded" in labels and "Prod Support mailbox" in labels
        assert r["ready_for_live"] is False and r["open_signoffs"] == len(r["signoffs"])
        assert c.post("/api/v1/pilot/signoffs/guardrails", json={"note": "signed in CAB"}).status_code == 200
        r2 = c.get("/api/v1/pilot/readiness").json()
        g = next(x for x in r2["signoffs"] if x["key"] == "guardrails")
        assert g["signed"] and g["signed_by"] == "dev.user" and r2["open_signoffs"] == r["open_signoffs"] - 1
        c.delete("/api/v1/pilot/signoffs/guardrails")
        assert c.post("/api/v1/pilot/signoffs/unknown", json={}).status_code == 404

        process_run(rid(), {"bot": "BOT_CSV", "user_id": "87654321"}, SAMPLE, origin="guard")
        html = c.get("/api/v1/pilot/report?days=1").text
        assert "Failures answered automatically" in html and "SHADOW" in html
        assert c.post("/api/v1/pilot/report/send").json()["notification_id"]
        text = c.get("/api/v1/reports/incidents.csv?days=7").text
        rows = list(csv.DictReader(io.StringIO(text)))
        assert any(x["bot"] == "BOT_CSV" for x in rows)
        assert "87654321" not in text and "user_id" not in rows[0]
