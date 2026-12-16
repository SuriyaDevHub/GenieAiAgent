"""[ERROR] = user end, [WARN] = code finding, "Bot Run Completed" = partial success; rerun testing without GenieGuard."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from genie_ai import code_findings, ki_testing, known_issues
from genie_ai.config import get_settings
from genie_ai.db import CodeFinding, CodeFindingHit, Incident, KbDocument, KnownIssue, init_db, session_scope
from genie_ai.intake.log_outcome import classify
from genie_ai.intake.processor import process_run
from tests.test_triage import log, rid

ERR = log("[INFO] : Loading bonds;", "[ERROR] : System.ArgumentOutOfRangeException: Index was out of range. Must be non-negative;")
OTHER = log("[INFO] : Loading bonds;", "[ERROR] : System.IO.FileNotFoundException: Could not find file 'C:\\in\\x.xlsx';")
WARN_OK = log("[INFO] : Loading bonds;", "[WARNING] : Grid refresh threw NullReferenceException, retried;",
              "[INFO] : Bot Run Completed;")
CLEAN = log("[INFO] : Loading bonds;", "[INFO] : Error count: 0;", "[INFO] : Bot Run Completed;")
PARTIAL = log("[INFO] : Loading bonds;", "[ERROR] : ISIN <ISIN_1> not found in ICON;",
              "[ERROR] : ISIN <ISIN_2> not found in ICON;", "[INFO] : Bot Run Partially Completed;")


def test_levels_decide_the_outcome():
    assert classify(CLEAN.decode()).kind == "clean"  # the word "Error" in a message does not fail the run
    w = classify(WARN_OK.decode())
    assert w.kind == "warnings" and w.completed and len(w.warnings) == 1
    p = classify(PARTIAL.decode())
    assert p.is_error and p.partial
    assert not classify(ERR.decode()).partial


def test_partial_success_tells_the_user_items_failed():
    inc = process_run(rid(), {"bot": "LVL", "task": "Bonds", "user_id": "u1"}, PARTIAL, origin="log_fallback")
    assert inc.decision["partial"]["completed"] and inc.decision["title"].startswith("Partly completed")
    assert "finished" in inc.decision["message"] and inc.evidence["outcome"]["partial"]


def test_warnings_become_code_findings_and_l2_fix_feeds_the_kb():
    inc = process_run(rid(), {"bot": "LVLW", "task": "Bonds", "user_id": "u1"},
                      log("[WARN] : Grid refresh slow for user 90000001;", "[ERROR] : System.TimeoutException: x;"),
                      origin="log_fallback")
    with session_scope() as s:
        f = s.scalar(select(CodeFinding).where(CodeFinding.bot == "LVLW"))
        assert f is not None and "90000001" not in f.message + f.sample  # masked
        hit = s.scalar(select(CodeFindingHit).where(CodeFindingHit.finding_id == f.id))
        assert hit.incident_id == inc.id
        fid = f.id
    d = code_findings.update(fid, "l2", l2_cause="Grid not ready", l2_fix="Bot 2.5 waits for the grid", status="acknowledged")
    assert d["in_kb"]
    with session_scope() as s:
        doc = s.get(KbDocument, s.get(CodeFinding, fid).kb_doc_id)
        assert doc.tier == "A" and doc.included and "waits for the grid" in doc.resolution
    code_findings.update(fid, "l2", status="ignored")
    with session_scope() as s:
        assert not s.get(KbDocument, s.get(CodeFinding, fid).kb_doc_id).included


def test_next_log_in_s3_counts_as_rerun_by_file_time_in_dev():
    from genie_ai.connectors.storage import get_store, reset_store
    from genie_ai.intake import poller

    get_settings.cache_clear()
    reset_store()
    init_db()
    store = get_store(get_settings())
    t1 = datetime.now(UTC) - timedelta(hours=3)
    t2 = t1 + timedelta(hours=1)  # still earlier than the processing time – the old rule ignored it
    folder = f"BOT_LOG/LV/Bond Rerun/{t1.year}/{t1.strftime('%B')}/"
    store.put(f"{folder}55556666_Log_{t1.strftime('%d%b%Y %I.%M.%S_%p')}.txt", ERR, "text/plain")
    poller._folders.clear()
    poller.poll_logs(store)
    store.put(f"{folder}55556666_Log_{t2.strftime('%d%b%Y %I.%M.%S_%p')}.txt", WARN_OK, "text/plain")
    poller._folders.clear()
    poller.poll_logs(store)
    with session_scope() as s:
        inc = s.scalar(select(Incident).where(Incident.bot == "LV"))
        assert (inc.outcome or {}).get("result") in ("success", "clean_run")  # DEV: a clean run proves no advice
        assert s.scalar(select(CodeFinding).where(CodeFinding.bot == "LV")) is not None


def test_upload_rerun_log(client):
    a = process_run(rid(), {"bot": "RRU", "task": "T", "user_id": "r1"}, ERR, origin="log_fallback")
    r = client.post(f"/api/v1/incidents/{a.id}/rerun-log", files={"file": ("ok.log", WARN_OK, "text/plain")}).json()
    assert r["result"] == "success" and r["state"] == "RESOLVED" and r["warnings"] == 1
    b = process_run(rid(), {"bot": "RRU", "task": "T", "user_id": "r2"}, ERR, origin="log_fallback")
    r = client.post(f"/api/v1/incidents/{b.id}/rerun-log", files={"file": ("bad.log", ERR, "text/plain")}).json()
    assert r["result"] == "failed" and r["new_incident_id"] and r["state"] == "FIX_FAILED"
    c = process_run(rid(), {"bot": "RRU", "task": "T", "user_id": "r3"}, ERR, origin="log_fallback")
    r = client.post(f"/api/v1/incidents/{c.id}/rerun-log", files={"file": ("other.log", OTHER, "text/plain")}).json()
    assert r["result"] == "other_error" and r["new_incident_id"]


def test_upload_rerun_logs_pass_a_known_issue_in_testing(client):
    a = process_run(rid(), {"bot": "RRK", "task": "T", "user_id": "k1"}, ERR, origin="log_fallback")
    b = process_run(rid(), {"bot": "RRK", "task": "T", "user_id": "k2"}, ERR, origin="log_fallback")
    with session_scope() as s:
        ki_id = s.get(Incident, b.id).known_issue_id
    known_issues.confirm(ki_id, "l2", jira_key="GIAT-950")
    ki_testing.on_jira_testing("GIAT-950", "*L2 Resolution:* fixed")
    for i in (a, b):
        client.post(f"/api/v1/incidents/{i.id}/rerun-log", files={"file": ("ok.log", CLEAN, "text/plain")})
    with session_scope() as s:
        assert s.get(KnownIssue, ki_id).status == "ready_to_close"
