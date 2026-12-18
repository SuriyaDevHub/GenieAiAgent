"""GenieGuard workbench: any test user (452xxxx), any known bot task, the outcome you choose."""

import json

import pytest

from genie_ai.config import get_settings
from genie_ai.db import BotTask, DependencyIncident, Incident, Run, init_db, session_scope


@pytest.fixture
def wb(monkeypatch, tmp_path):
    from genie_ai.connectors.storage import reset_store
    from genie_ai.sim import workbench as w
    from genie_ai.sim.guard import Guard

    monkeypatch.setenv("GENIE_STORAGE_BACKEND", "local")
    monkeypatch.setenv("GENIE_LOCAL_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("GENIE_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    reset_store()
    init_db()
    with session_scope() as s:
        for bot, task in (("IM", "DMDS Bond Set-up"), ("OPS", "Cash Recon")):
            if not s.query(BotTask).filter_by(bot=bot, task=task).first():
                s.add(BotTask(bot=bot, task=task, enabled=True, runs=0))
    monkeypatch.setattr(w, "_guard", Guard(interactive=False, poll_here=True, hang_s=2, speed=0, wait_s=15))
    yield w
    with session_scope() as s:
        for o in s.query(DependencyIncident).filter(DependencyIncident.state.in_(("OPEN", "SUSPECTED"))):
            o.state = "RECOVERED"
        for i in s.query(Incident):
            if (i.evidence or {}).get("simulated") and i.state not in ("RESOLVED", "CLOSED"):
                i.state = "CLOSED"
    monkeypatch.undo()
    get_settings.cache_clear()
    reset_store()


def test_only_452_test_users_and_only_known_tasks(wb):
    with pytest.raises(wb.WorkbenchError):
        wb.save_user("90000001", "Someone")
    with pytest.raises(wb.WorkbenchError):
        wb.save_user("45200011", "Eight digits")
    u = wb.save_user("4520001", "Priya", ["OPS/Cash Recon", "XX/Not a task"])
    assert u["tasks"] == ["OPS/Cash Recon"]
    assert wb.save_user("4520001", "Priya R")["tasks"] == ["OPS/Cash Recon"]  # renaming keeps the tasks
    assert [x["user"] for x in wb.load_users()] == ["4520001"]
    assert "XX/Not a task" not in {t["ref"] for t in wb.catalog()}
    wb.remove_user("4520001")
    assert wb.load_users() == []


def test_logs_use_the_chosen_bot_and_a_custom_error():
    from genie_ai.sim import workbench as w

    lines = w.lines_for("bot-defect", "OPS", "Cash Recon")
    assert any("Genie.OPS." in x for ln in lines for x in ln.stack) and not any("Genie.IM." in x for ln in lines for x in ln.stack)
    lines = w.lines_for("custom", "OPS", "Cash Recon", exc_type="System.TimeoutException", message="ICON did not respond")
    assert lines[-1].text == "System.TimeoutException: ICON did not respond"
    with pytest.raises(w.WorkbenchError):
        w.lines_for("custom", "OPS", "Cash Recon", exc_type="rm -rf /", message="x")


def test_every_offered_system_is_recognised(wb):
    systems = wb.systems_for("OPS", "Cash Recon")
    assert any(s["id"] == "PRICING_API" for s in systems)
    from genie_ai.triage.knowledge import get_knowledge

    deps = get_knowledge(get_settings()).dependencies
    assert all(deps[s["id"]].evidence_in(s["text"]) for s in systems)


def test_a_test_user_runs_another_bots_task_end_to_end(wb):
    wb.save_user("4520002", "Ravi", ["OPS/Cash Recon"])
    pc = wb.Workbench().pc("4520002")
    pc.run("OPS/Cash Recon", "file-locked")
    pc.join()
    snap = pc.snapshot()
    assert snap["phase"] == "answer" and snap["doc"]["user_steps"], snap
    rid = pc.failed["run_id"]
    meta = json.loads(wb.guard().store.get(f"incidents/incoming/{rid}/meta.json"))
    assert meta["bot"] == "OPS" and meta["user_id"] == "4520002" and meta["simulated"] is True
    pc.rerun(works=True)
    pc.join()
    assert pc.snapshot()["phase"] == "done"
    runs = pc.runs()
    assert runs and runs[0]["bot"] == "OPS" and runs[0]["state"] == "RESOLVED" and runs[0]["simulated"]


def test_system_down_then_preflight_holds_the_next_run(wb):
    w = wb.Workbench()
    pricing = next(s for s in wb.systems_for("IM", "DMDS Bond Set-up") if s["id"] == "PRICING_API")
    for n, user in enumerate(("4520003", "4520004")):
        wb.save_user(user, f"Tester {n}", ["IM/DMDS Bond Set-up"])
    first, second = w.pc("4520003"), w.pc("4520004")
    first.run("IM/DMDS Bond Set-up", "system-down", system=pricing)
    first.join()
    snap = first.snapshot()
    assert snap["phase"] == "answer" and snap["doc"]["rerun"]["mode"] == "on_recovery"
    with session_scope() as s:
        assert s.query(DependencyIncident).filter_by(dependency_id="PRICING_API", state="OPEN").count() == 1
    second.run("IM/DMDS Bond Set-up", "clean")  # the next user's GenieGuard checks the systems first
    second.join()
    snap = second.snapshot()
    assert snap["phase"] == "blocked" and snap["blocked"][0]["name"]
    second.run_anyway()
    second.join()
    assert second.snapshot()["phase"] == "done"
    with session_scope() as s:  # the outage closes → the first user's window offers the rerun
        for o in s.query(DependencyIncident).filter_by(dependency_id="PRICING_API", state="OPEN"):
            o.state = "RECOVERED"
    from genie_ai.intake.processor import publish_dependencies

    publish_dependencies(wb.guard().store)
    assert first.check_fixes() and first.snapshot()["phase"] == "fix_ready"


def test_hang_uses_the_chosen_seconds(wb):
    wb.save_user("4520005", "Hang", ["OPS/Cash Recon"])
    pc = wb.Workbench().pc("4520005")
    pc.run("OPS/Cash Recon", "hang", hang_s=5)
    pc.join()
    with session_scope() as s:
        r = s.get(Run, pc.failed["run_id"])
        assert r.failure_type == "HANG"


def test_the_windows_app_imports_without_tkinter_and_offers_rerun_correctly():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "tools" / "genieguard_sim" / "workbench.py"
    spec = importlib.util.spec_from_file_location("wb_app", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # tkinter is only imported when a window opens
    assert mod._rerun_allowed({"phase": "fix_ready", "doc": None})
    assert mod._rerun_allowed({"phase": "answer", "doc": {"rerun": {"allowed": False, "mode": "offer"}}})
    assert not mod._rerun_allowed({"phase": "answer", "doc": {"rerun": {"allowed": False, "mode": "on_recovery"}}})
    assert not mod._rerun_allowed({"phase": "answer", "doc": {"rerun": {"allowed": False, "mode": "none"}}})


def test_the_app_says_which_database_it_reads_and_why_a_list_is_empty(wb):
    label = wb.database_label()
    assert label and "@" not in label and "password" not in label.lower()
    c = wb.catalog_counts()
    assert c["all"] >= 2 and c["disabled"] >= 0
