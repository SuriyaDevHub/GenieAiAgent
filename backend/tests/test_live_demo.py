"""Admin → Live demo: three fake users played in real time through the GenieGuard mailbox."""

import time

import pytest

from genie_ai.config import get_settings
from genie_ai.db import Incident, KnownIssue, init_db, session_scope


@pytest.fixture
def demo(monkeypatch, tmp_path):
    from genie_ai.connectors.storage import reset_store
    from genie_ai.sim import demo as d
    from genie_ai.sim.guard import Guard

    monkeypatch.setenv("GENIE_STORAGE_BACKEND", "local")
    monkeypatch.setenv("GENIE_LOCAL_STORE_DIR", str(tmp_path / "store"))
    get_settings.cache_clear()
    reset_store()
    init_db()
    d._states.clear()
    d._threads.clear()
    monkeypatch.setattr(d, "_guard", Guard(interactive=False, poll_here=False, hang_s=0, speed=0, wait_s=10))
    yield d
    for t in list(d._threads.values()):
        t.join(timeout=20)
    _close_outages()
    d.reset("tester")  # shared test database: leave no open simulated outage or known issue behind
    d._states.clear()
    monkeypatch.undo()
    get_settings.cache_clear()
    reset_store()


def _close_outages():
    from genie_ai.db import DependencyIncident

    with session_scope() as s:
        for o in s.query(DependencyIncident).filter(DependencyIncident.state.in_(("OPEN", "SUSPECTED"))):
            o.state = "RECOVERED"


def _wait_idle(d, pids, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if d._starting():
            time.sleep(0.1)
            continue
        if all(not d._state(p)["busy"] for p in pids) and all(p in d._threads for p in pids):
            for p in pids:
                d._threads[p].join(timeout=5)
            return
        time.sleep(0.1)
    raise AssertionError("demo PCs still busy")


def test_act_1_plays_one_user_end_to_end_and_the_rerun_resolves_it(demo):
    demo.reset("tester")
    demo.start_act("1", "tester")
    _wait_idle(demo, ["asha"])
    v = demo.view("asha")
    assert v["phase"] == "answer" and v["doc"] and v["doc"]["user_steps"]
    demo.act_on("asha", "rerun")
    _wait_idle(demo, ["asha"])
    assert demo.view("asha")["phase"] == "done"
    checks = demo.checklist("1")
    assert checks and all(c["done"] for c in checks), checks
    steps = [s["step"] for s in demo.journey("asha")]
    assert "Upload" in steps and "Incident" in steps
    with session_scope() as s:
        inc = s.query(Incident).order_by(Incident.id.desc()).first()
        assert inc.state == "RESOLVED" and inc.evidence.get("simulated")


def test_reset_closes_only_simulated_items(demo):
    demo.reset("tester")
    demo.start_act("3", "tester")
    _wait_idle(demo, ["asha", "ben", "chen"])
    with session_scope() as s:
        real = KnownIssue(bot="REAL_BOT", match_kind="error", match_key="real-one", title="Real issue",
                          category="BOT_DEFECT", status="confirmed")
        s.add(real)
        s.flush()
        real_id = real.id
        sim_ki = {i.known_issue_id for i in s.query(Incident) if (i.evidence or {}).get("simulated") and i.known_issue_id}
    assert sim_ki, "act 3 should group the three failures"
    out = demo.reset("tester")
    assert out["dismissed"] >= 1 and out["closed"] >= 1
    with session_scope() as s:
        assert s.get(KnownIssue, real_id).status == "confirmed"
        assert all(s.get(KnownIssue, k).status == "dismissed" for k in sim_ki)
        assert all(i.state in ("RESOLVED", "CLOSED") for i in s.query(Incident) if (i.evidence or {}).get("simulated"))


def test_simulated_reruns_never_count_as_proof(demo, monkeypatch):
    from genie_ai.intake import lifecycle

    calls = []
    monkeypatch.setattr(lifecycle, "track_answer", lambda *a, **k: calls.append(a))
    demo.reset("tester")
    demo.start_act("1", "tester")
    _wait_idle(demo, ["asha"])
    demo.act_on("asha", "rerun")
    _wait_idle(demo, ["asha"])
    assert not calls


def test_the_live_demo_is_refused_outside_dev_and_uat(monkeypatch):
    monkeypatch.setenv("GENIE_ENV", "prod")
    get_settings.cache_clear()
    from genie_ai.sim import demo as d

    assert not d.allowed()
    with pytest.raises(d.DemoError):
        d.guard()
    monkeypatch.undo()
    get_settings.cache_clear()


def test_demo_api_is_for_managers_only(client):
    from genie_ai.auth import allowed

    assert allowed("manager", "POST", "/demo/acts/1/start")
    assert not allowed("admin", "GET", "/demo") and not allowed("viewer", "GET", "/demo")
    r = client.get("/api/v1/demo")
    assert r.status_code == 200 and r.json()["allowed"] is True


def test_after_an_outage_is_closed_genieguard_offers_the_rerun(demo):
    from genie_ai.db import DependencyIncident
    from genie_ai.intake.processor import publish_dependencies

    demo.reset("tester")
    demo.start_act("2", "tester")
    _wait_idle(demo, ["asha", "ben", "chen"])
    v = demo.view("asha")
    assert v["phase"] == "answer" and v["doc"]["rerun"]["mode"] == "on_recovery"
    with session_scope() as s:
        for d in s.query(DependencyIncident).filter(DependencyIncident.state.in_(("OPEN", "SUSPECTED"))):
            d.state = "RECOVERED"
    publish_dependencies(demo.guard().store)
    demo._state("asha")["checked_at"] = 0
    v = demo.view("asha")
    assert v["phase"] == "fix_ready" and v["doc"]["rerun"]["allowed"] and "back" in v["doc"]["title"]
