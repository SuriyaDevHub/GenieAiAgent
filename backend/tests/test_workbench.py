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


def test_long_runs_are_reported_not_stopped_and_a_later_failure_links(wb):
    from sqlalchemy import select

    from genie_ai.db import Incident, LongRun
    from genie_ai.intake.poller import poller

    wb.save_user("4520006", "Slow", ["OPS/Cash Recon"])
    pc = wb.Workbench().pc("4520006")
    pc.run("OPS/Cash Recon", "long-ok", hang_s=5)
    pc.join()
    poller.poll_once()
    with session_scope() as s:
        lr = s.scalar(select(LongRun).where(LongRun.user_id == "4520006"))
        assert lr.state == "FINISHED" and lr.simulated and len(lr.points) >= 1
        assert s.scalar(select(Incident).where(Incident.run_id == lr.run_id)) is None  # not an error
    pc.run("OPS/Cash Recon", "long-fail", hang_s=5)
    pc.join()
    poller.poll_once()
    with session_scope() as s:
        lr = s.scalar(select(LongRun).where(LongRun.run_id == pc.failed["run_id"]))
        inc = s.scalar(select(Incident).where(Incident.run_id == lr.run_id))
        assert lr.state == "FAILED" and lr.incident_id == inc.id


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


def test_tasks_come_from_the_bot_log_folders_too(wb, tmp_path, monkeypatch):
    store = wb.guard().store
    for key in ("BOT_LOG/FX/Rate Upload/2026/December/4520001_Log.txt", "BOT_LOG/FX/Rate Check/2026/May/x.txt",
                "BOT_LOG/IM_SIM/DMDS Bond Set-up/2026/December/x.txt", "BOT_LOG/OPS/Cash Recon/2026/May/y.txt"):
        store.put(key, b"x")
    assert wb.logs_root() == "BOT_LOG/"
    got = wb.refresh_from_logs()
    assert got["bots"] == 2 and got["tasks"] == 3  # FX ×2, OPS ×1 – the simulator's folder is left out
    cat = {t["ref"]: t["source"] for t in wb.catalog()}
    assert cat["FX/Rate Upload"] == "BOT_LOG" and cat["OPS/Cash Recon"] == "Genie Pulse + BOT_LOG"
    assert cat["IM/DMDS Bond Set-up"] == "Genie Pulse" and not any("_SIM" in r for r in cat)
    with session_scope() as s:  # switched off in Bots & tasks → not offered, even if the folder exists
        s.query(BotTask).filter_by(bot="OPS", task="Cash Recon").one().enabled = False
    assert "OPS/Cash Recon" not in {t["ref"] for t in wb.catalog()}
    assert wb.save_user("4520009", "Fx tester", ["FX/Rate Upload"])["tasks"] == ["FX/Rate Upload"]
    monkeypatch.setenv("GENIE_INTAKE_LOG_PREFIX", "BOT_LOG/IM/")
    monkeypatch.setenv("GENIE_LOG_KEY_PATTERN", "{task}/{year}/{month}/{user_id}_Log.txt")
    get_settings.cache_clear()
    assert wb.logs_root() == "BOT_LOG/"  # all bots, also when the intake reads only one


def test_close_guard_keep_the_failed_run_then_start_again_checks_first(wb):
    wb.save_user("4520006", "Closer", ["OPS/Cash Recon"])
    w = wb.Workbench()
    pc = w.pc("4520006")
    pc.run("OPS/Cash Recon", "bot-defect")
    pc.join()
    rid = pc.failed["run_id"]
    pc.stop_guard()
    assert pc.snapshot()["phase"] == "off" and not pc.check_fixes()  # closed: nothing is checked
    again = wb.Workbench().pc("4520006")  # the app was restarted: the open failed run is still known
    assert again.failed["run_id"] == rid and again.snapshot()["phase"] == "off"
    store = wb.guard().store  # meanwhile L2's fix is ready (what Genie Pulse writes for In Testing / Done)
    doc = json.loads(store.get(f"incidents/status/{rid}.json"))
    doc.update(state="FIX_READY", title="A fix is ready – please run the task again")
    store.put(f"incidents/status/{rid}.json", json.dumps(doc).encode())
    again.start_guard()
    snap = again.snapshot()
    assert snap["guard_on"] and snap["phase"] == "fix_ready" and "fix ready" in snap["decided"]
    again.rerun(works=True)
    again.join()
    assert again.snapshot()["phase"] == "done" and again.failed is None
    assert any(e["user"] == "4520006" and "GenieGuard started" in e["text"] for e in wb.timeline())


def test_ticket_changes_reach_the_open_window_and_the_mailbox_lists_the_users_mail(wb):
    wb.save_user("4520007", "Mail", ["OPS/Cash Recon"])
    pc = wb.Workbench().pc("4520007")
    pc.run("OPS/Cash Recon", "bot-defect")
    pc.join()
    rid = pc.failed["run_id"]
    store = wb.guard().store
    doc = json.loads(store.get(f"incidents/status/{rid}.json"))
    doc["ticket"] = {"key": "GIAT-9", "state": "already_raised", "action": "add_me",
                     "message": "Ticket already raised – GIAT-9. Genie support is working on it."}
    store.put(f"incidents/status/{rid}.json", json.dumps(doc).encode())
    assert pc.check_fixes()
    snap = pc.snapshot()
    assert snap["ticket"]["action"] == "add_me" and "GIAT-9 already open" in snap["decided"]
    from genie_ai.db import Notification

    with session_scope() as s:
        s.add(Notification(kind="ticket_raised", dedupe_key=f"t-{rid}", targets=["user:4520007"], subject="Ticket GIAT-9",
                           body_html="<p>Hello&nbsp;Mail</p><br><b>GIAT-9</b>", status="preview"))
        s.add(Notification(kind="x", dedupe_key=f"o-{rid}", targets=["user:4520008"], subject="Other", body_html="",
                           status="preview"))
    box = wb.mailbox("4520007")
    assert [m["subject"] for m in box] == ["Ticket GIAT-9"] and box[0]["body"] == "Hello Mail\nGIAT-9"


def test_two_users_one_known_problem_ticket_requested_shows_in_both_windows(wb, monkeypatch):
    """Two test users hit the same bot defect in different tasks: grouped at once; A raises the ticket → B's
    window says it is being raised (no second Raise ticket) and tells why there is no number yet."""
    monkeypatch.setenv("GENIE_JIRA_ENABLED", "false")
    from genie_ai.config import get_settings

    get_settings.cache_clear()
    wb.save_user("4520011", "Ann", ["OPS/Cash Recon", "OPS/Fee Recon"])
    wb.save_user("4520012", "Bo", ["OPS/Cash Recon", "OPS/Fee Recon"])
    w = wb.Workbench()
    a, b = w.pc("4520011"), w.pc("4520012")
    a.run("OPS/Cash Recon", "bot-defect")
    a.join()
    b.run("OPS/Fee Recon", "bot-defect")
    b.join()
    a.check_fixes(force=True)
    assert a.snapshot()["doc"].get("known_issue") and b.snapshot()["doc"].get("known_issue")
    a.ticket("please fix")
    assert "Jira is off" in a.snapshot()["why_no_ticket"]
    b.check_fixes(force=True)
    tb = b.snapshot()["ticket"]
    assert tb["state"] == "requested" and "being raised" in tb["message"]
    assert "Jira is off" in b.snapshot()["why_no_ticket"]
    get_settings.cache_clear()


def test_checks_are_per_task_never_block_and_a_working_rerun_marks_the_user_recovered(wb):
    """The checklist scenarios: another task is unaffected; an open ticket only informs; the same error again →
    'you are already on it' (no new ticket); a clean run while the ticket is open → recovered, ticket stays open."""
    from genie_ai import known_issues
    from genie_ai.intake import lifecycle
    from genie_ai.intake.followup import create_ticket_request
    from genie_ai.integrations import jira, jira_format

    wb.save_user("4520020", "Tasks", ["OPS/Cash Recon", "IM/DMDS Bond Set-up"])
    pc = wb.Workbench().pc("4520020")
    pc.run("OPS/Cash Recon", "bot-defect")
    pc.join()
    first = pc.failed["run_id"]
    # 1) another task of the user: runs normally, the open failure of Cash Recon stays
    pc.run("IM/DMDS Bond Set-up", "clean")
    pc.join()
    snap = pc.snapshot()
    assert snap["phase"] == "done" and [i["task"] for i in snap["open_issues"]] == ["Cash Recon"]
    # L2 has a ticket for Cash Recon
    create_ticket_request(first, source="user", user_id="4520020")
    with session_scope() as s:
        inc = s.query(Incident).filter_by(run_id=first).one()
        ki_id = inc.known_issue_id
    assert ki_id
    known_issues.confirm(ki_id, "l2", jira_key="GIAT-4520")
    pc.check_updates()
    # 2) the same task again: the pre-flight only informs; Run anyway starts it
    pc.run("OPS/Cash Recon", "same-open")
    pc.join()
    snap = pc.snapshot()
    assert snap["phase"] == "notice" and snap["notice"]["task"] == "Cash Recon"
    pc.run_anyway()
    pc.join()
    # 3) the same error again: joined to the ticket, the user is already on it – no Raise ticket / Add me
    t = pc.snapshot()["ticket"]
    assert t["key"] == "GIAT-4520" and t["state"] == "already_on" and t["action"] == "none"
    second = pc.failed["run_id"]
    with session_scope() as s:
        assert s.query(Incident).filter_by(run_id=second).one().known_issue_id == ki_id
    # 4) the task works again while the ticket is open: recovered, still listed in Users Affected, ticket open
    pc.rerun(works=True)
    pc.join()
    assert pc.snapshot()["open_issues"] == []
    with session_scope() as s:
        i2 = s.query(Incident).filter_by(run_id=second).one()
        assert i2.state == "RESOLVED" and i2.closed_reason == lifecycle.RECOVERED
        from genie_ai.db import KnownIssue

        assert s.get(KnownIssue, ki_id).status == "confirmed"
    assert "4520020 (asked to be updated) (recovered)" in jira_format.users_section(jira.members_for(ki_id=ki_id)) \
        or "4520020 (recovered)" in jira_format.users_section(jira.members_for(ki_id=ki_id))


def test_running_a_task_starts_genieguard_like_the_wrapper(wb):
    wb.save_user("4520021", "Wrapper", ["OPS/Cash Recon"])
    pc = wb.Workbench().pc("4520021")
    pc.stop_guard()
    pc.run("OPS/Cash Recon", "clean")
    pc.join()
    snap = pc.snapshot()
    assert snap["guard_on"] and snap["phase"] == "done"
    assert any("GenieGuard started" in n for n in snap["notes"])


def test_preflight_finds_a_pending_failure_on_the_server_when_the_pc_forgot_it(wb):
    from genie_ai.intake import user_open

    wb.save_user("4520031", "New PC", ["OPS/Cash Recon"])
    pc = wb.Workbench().pc("4520031")
    pc.run("OPS/Cash Recon", "file-locked")
    pc.join()
    rid = pc.failed["run_id"]
    pc.open.clear()  # the window was closed / the PC replaced: nothing known locally
    user_open.publish(wb.guard().store)
    pc.run("OPS/Cash Recon", "clean")
    pc.join()
    snap = pc.snapshot()
    assert snap["phase"] == "notice" and snap["notice"]["server"] and "count as your rerun" in snap["notice"]["status"]
    pc.run_anyway()
    pc.join()
    with session_scope() as s:  # the clean run was reported as the rerun of the failure the server knew about
        inc = s.query(Incident).filter_by(run_id=rid).one()
        assert inc.state in ("RESOLVED", "CLOSED") and (inc.outcome or {}).get("rerun_run_id")


def test_scenario_packs_play_by_themselves_and_pause_for_the_presenter(wb, monkeypatch):
    """Two bots fail in the same shared code: each gets its own known issue and Correlation suggests the link;
    the pack pauses at the manual step until Continue."""
    import time

    from genie_ai import correlation
    from genie_ai.sim import packs

    with session_scope() as s:
        s.add(BotTask(bot="IM", task="Fund Set-up", enabled=True, runs=0))
    r = packs.refs()
    assert r["X1"].split("/")[0] == r["X2"].split("/")[0] != r["Y1"].split("/")[0]
    p = packs.Player(wb.Workbench())
    p.play(["two-bots-same-error", "data-warnings"])
    end = time.time() + 60
    while time.time() < end and not p.state()["waiting"]:
        time.sleep(0.2)
    st = p.state()
    assert st["waiting"] and st["look"] == "/incidents/correlation" and st["failed"] == 0, st["log"]
    c = correlation.build(days=1, include_simulated=True)
    assert any(len(x["bots"]) >= 2 for x in c["shared_code"])
    assert any(s["why"].startswith("same") for s in c["suggestions"])
    p.resume()
    while time.time() < end and p.state()["pack"] != "data-warnings":
        time.sleep(0.2)
    while time.time() < end and not p.state()["waiting"]:
        time.sleep(0.2)
    assert p.state()["look"] == "/incidents/data-warnings"
    p.resume()
    while time.time() < end and p.state()["running"]:
        time.sleep(0.2)
    assert not p.state()["running"] and p.state()["failed"] == 0, p.state()["log"]
