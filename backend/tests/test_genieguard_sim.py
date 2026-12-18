"""The Python GenieGuard simulator (tools/genieguard_sim): scenario logs, the mailbox round trip and the IM_SIM folder."""

import sys
from datetime import date, datetime
from pathlib import Path

import pytest

SIM_DIR = Path(__file__).resolve().parents[2] / "tools" / "genieguard_sim"
sys.path.insert(0, str(SIM_DIR))

import scenarios as sc  # noqa: E402

from genie_ai.config import get_settings  # noqa: E402
from genie_ai.db import Incident, init_db, session_scope  # noqa: E402


def _text(s: sc.Scenario, user: str) -> str:
    return "\n".join(sc.render(sc.header(s.task_for(user), user, s.mode) + s.lines, datetime(2026, 12, 18, 9, 0, 0)))


@pytest.mark.parametrize("s", sc.SCENARIOS, ids=lambda s: s.key)
def test_every_scenario_log_reads_the_way_it_is_meant_to(s):
    from genie_ai.intake.log_outcome import classify

    out = classify(_text(s, s.users[0]), ["duplicate", "invalid", "missing", "not found in"])
    if s.end == "clean":
        assert out.kind in ("clean", "warnings") and not out.errors
        if s.key == "code-warning":
            assert out.kind == "warnings" and out.warnings and not out.data_warnings
    elif s.end == "partial":
        assert out.partial and out.data_warnings
    elif s.end == "error":
        assert out.kind == "error" and not out.partial
    # every log uses the real bot's line format and only fake users
    assert all(u.startswith("900000") for u in s.users)


@pytest.fixture
def guard(monkeypatch, tmp_path):
    from genie_ai.connectors.storage import reset_store

    monkeypatch.setenv("GENIE_STORAGE_BACKEND", "local")
    monkeypatch.setenv("GENIE_LOCAL_STORE_DIR", str(tmp_path / "store"))
    get_settings.cache_clear()
    reset_store()
    init_db()
    import guard as gg

    g = gg.Guard(interactive=False, poll_here=True, hang_s=0, speed=0, wait_s=5)
    yield g
    monkeypatch.undo()
    get_settings.cache_clear()
    reset_store()


def test_a_simulated_failure_goes_through_the_mailbox_and_a_rerun_resolves_it(guard):
    s = sc.find("file-locked")
    guard.play(s, s.users[0], action="rerun", rerun="ok", check_systems=False)
    run = guard.state.last_failed(s.users[0], s.task, "guard")
    assert run, "the failed run was recorded"
    assert guard.store.get(f"incidents/status/{run['run_id']}.json"), "Genie Pulse answered GenieGuard"
    with session_scope() as db:
        inc = db.query(Incident).filter(Incident.run_id == run["run_id"]).one()
        assert (inc.evidence or {}).get("simulated") is True
        assert inc.rule_id == "FILE_LOCKED"
        assert inc.state == "RESOLVED"  # the rerun worked → outcome 'success'


def test_the_simulator_writes_bot_logs_only_into_the_sim_folder_and_real_scans_skip_it(guard):
    from genie_ai.intake import log_scan

    s = sc.find("code-warning")
    guard.play(s, s.users[0], mode="botlog")
    key = [k for r in guard.state.data["runs"] for k in r.get("log_keys", [])][-1]
    assert key.startswith(log_scan.sim_prefix(get_settings())) and "_SIM/" in key
    today = date.today()
    sim = log_scan.scan(today, today, source="sim")
    assert [(t["bot"], t["task"], t["found"]) for t in sim["tasks"]] == [("IM", s.task, 1)]
    real = log_scan.scan(today, today)
    assert all(t["found"] == 0 or t["task"] != s.task for t in real["tasks"])


def test_the_simulator_refuses_production(monkeypatch):
    import guard as gg

    monkeypatch.setenv("GENIE_ENV", "prod")
    get_settings.cache_clear()
    try:
        with pytest.raises(gg.SimError):
            gg.Guard(interactive=False)
        with pytest.raises(ValueError):
            from genie_ai.intake import log_scan

            log_scan.base_for("sim", get_settings())
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
