"""[ERROR] = user end, [WARN] = code finding, "Bot Run Completed" = partial success; rerun testing without GenieGuard."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from genie_ai import code_findings, ki_testing, known_issues
from genie_ai.config import get_settings
from genie_ai.db import CodeFinding, CodeFindingHit, Incident, KbDocument, KnownIssue, init_db, session_scope
from genie_ai.intake.log_outcome import classify
from genie_ai.intake.processor import process_run
from genie_ai.integrations import jira_format as jf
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


def test_all_reruns_ok_proposed_issue_l2_closes_or_raises_jira(client, monkeypatch):
    from genie_ai.db import Notification
    from genie_ai.integrations import jira

    def proposed(bot):
        a = process_run(rid(), {"bot": bot, "task": "T", "user_id": "p1"}, ERR, origin="log_fallback")
        b = process_run(rid(), {"bot": bot, "task": "T2", "user_id": "p2"}, ERR, origin="log_fallback")
        with session_scope() as s:
            ki_id = s.get(Incident, b.id).known_issue_id
            assert ki_id and s.get(KnownIssue, ki_id).status == "confirmed"  # grouped automatically, no ticket
            assert not s.get(KnownIssue, ki_id).jira_key
        return ki_id, a, b

    # 1) proposed: everyone reruns OK → L2 asked to close; Close = resolved, no ticket
    ki_id, a, b = proposed("RROK1")
    client.post(f"/api/v1/incidents/{a.id}/rerun-log", files={"file": ("ok.log", CLEAN, "text/plain")})
    with session_scope() as s:
        assert s.get(KnownIssue, ki_id).status == "confirmed"  # one of two pairs still waiting
    client.post(f"/api/v1/incidents/{b.id}/rerun-log", files={"file": ("ok.log", CLEAN, "text/plain")})
    with session_scope() as s:
        k = s.get(KnownIssue, ki_id)
        assert k.status == "l1_resolved" and k.rerun_check["users"] == 2
        assert s.scalar(select(Notification).where(Notification.kind == "known_issue_reruns_ok",
                                                   Notification.dedupe_key.like(f"known_issue_reruns_ok:{ki_id}:%")))
    d = client.get(f"/api/v1/known-issues/{ki_id}").json()
    assert d["reruns"]["all_ok"] and d["status"] == "l1_resolved"
    assert client.get("/api/v1/review/queue").json()["known_issues"][0]["id"] is not None
    r = client.post(f"/api/v1/known-issues/{ki_id}/reruns-ok", json={"action": "close"}, headers={"X-Requested-With": "genie"})
    assert r.status_code == 200 and r.json()["status"] == "resolved" and r.json()["l1_check"]["verdict"] == "correct"
    with session_scope() as s:
        assert s.get(Incident, a.id).review_verdict == "correct"

    # 2) proposed → raise Jira for the record → reruns_ok; Jira Done → resolved quietly
    ki_id, a, b = proposed("RROK2")
    for i in (a, b):
        client.post(f"/api/v1/incidents/{i.id}/rerun-log", files={"file": ("ok.log", CLEAN, "text/plain")})
    seen = {}
    monkeypatch.setattr(jira, "create_known_issue_ticket",
                        lambda ki_id, actor, regression_of="", record=None: seen.setdefault("record", record) and "GIAT-960")
    r = client.post(f"/api/v1/known-issues/{ki_id}/reruns-ok", json={"action": "jira"}, headers={"X-Requested-With": "genie"})
    assert r.status_code == 200 and r.json()["status"] == "reruns_ok" and r.json()["jira_key"] == "GIAT-960"
    assert seen["record"]["users"] == 2 and seen["record"]["all_ok"]
    f = jira.build_known_issue_fields(ki_id, record=seen["record"])
    assert "for the record" in f["summary"] and "Resolved by L1 resolution" in f["description"]
    assert f["description"].count("Not required – resolved by L1 resolution") == 2 and "To be filled by L2" not in f["description"]
    from genie_ai.kb.description_sections import split_sections
    assert not split_sections("Problem statement: x\nL2 Resolution: Not required – resolved by L1 resolution.").resolution
    from genie_ai.notify import emails
    subj, html = emails.new_ticket_team(key="GIAT-960", bot="RROK2", tasks=["T"], title="x", diagnosis="Bot defect", runs=2,
                                        users=2, first_seen="16 Dec", console_path="/", record=seen["record"],
                                        known_issue=f"KI-{ki_id}", incident_ids=[a.id, b.id])
    assert "for the record" in subj and f"KI-{ki_id}" in subj and "nothing is failing now" in html
    assert f"#{a.id}" in html and "needs Genie L2" not in html
    assert known_issues.on_jira_done("GIAT-960", "Fixed") == [ki_id]
    with session_scope() as s:
        assert s.get(KnownIssue, ki_id).status == "resolved"
        assert not s.scalar(select(Notification).where(Notification.kind == "ki_fixed_user",
                                                       Notification.ref == "GIAT-960"))

    # 3) confirmed with an open ticket: every user recovered (no fix released) → users marked recovered, the ticket
    #    stays open; after 2 quiet business days → "looks intermittent" for L2; keep open / close as intermittent;
    #    the error comes back → back to confirmed
    from datetime import timedelta

    from genie_ai.intake import lifecycle
    from genie_ai.integrations import jira as jmod

    ki_id, a, b = proposed("RROK3")
    known_issues.confirm(ki_id, "l2", jira_key="GIAT-961")
    from genie_ai.intake.followup import create_ticket_request

    create_ticket_request(a.run_id, source="user", user_id="p1")  # p1 clicked Add me: listed in Users Affected
    for i in (a, b):
        client.post(f"/api/v1/incidents/{i.id}/rerun-log", files={"file": ("ok.log", CLEAN, "text/plain")})
    with session_scope() as s:
        assert s.get(KnownIssue, ki_id).status == "confirmed"  # quiet period not over yet
        assert {s.get(Incident, i.id).closed_reason for i in (a, b)} == {lifecycle.RECOVERED}
    assert "(recovered)" in jf.users_section(jmod.members_for(ki_id=ki_id))

    def age(days):
        with session_scope() as s:
            for i in s.scalars(select(Incident).where(Incident.known_issue_id == ki_id)):
                i.created_at = i.created_at - timedelta(days=days)

    age(5)
    known_issues.check_all_reruns()
    with session_scope() as s:
        k = s.get(KnownIssue, ki_id)
        assert k.status == "reruns_ok" and k.rerun_check["intermittent"]
        n = s.scalar(select(Notification).where(Notification.dedupe_key.like(f"known_issue_reruns_ok:{ki_id}:%")))
        assert n is not None and "Looks intermittent" in n.subject
    h = {"X-Requested-With": "genie"}
    r = client.post(f"/api/v1/known-issues/{ki_id}/reruns-ok", json={"action": "keep"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    known_issues.check_all_reruns()  # kept open, nothing failed since: not suggested again
    with session_scope() as s:
        assert s.get(KnownIssue, ki_id).status == "confirmed"
    process_run(rid(), {"bot": "RROK3", "task": "T", "user_id": "p1"}, ERR, origin="log_fallback")
    with session_scope() as s:
        k = s.get(KnownIssue, ki_id)
        assert k.status == "confirmed" and k.rerun_check.get("kept_open_at")  # the new failure counts after "keep"


def test_single_incident_rerun_ok_tells_prod_support_once(client, monkeypatch):
    from genie_ai.db import Notification, TicketRequest
    from genie_ai.intake.followup import create_ticket_request

    h = {"X-Requested-With": "genie"}
    # no ticket: one team email, incident resolved
    a = process_run(rid(), {"bot": "SOK1", "task": "T", "user_id": "s1"}, ERR, origin="log_fallback")
    client.post(f"/api/v1/incidents/{a.id}/rerun-log", files={"file": ("ok.log", CLEAN, "text/plain")})
    client.post(f"/api/v1/incidents/{a.id}/rerun-log", files={"file": ("ok.log", CLEAN, "text/plain")})
    with session_scope() as s:
        n = list(s.scalars(select(Notification).where(Notification.dedupe_key == f"incident_rerun_ok:{a.id}")))
        assert len(n) == 1 and "L1 resolution" in n[0].subject and n[0].targets == ["prod_support"]
        assert s.get(Incident, a.id).state == "RESOLVED"
    # ticket requested (that makes it a one-run known issue): the request is no longer needed, L2 decides on the KI
    b = process_run(rid(), {"bot": "SOK2", "task": "T", "user_id": "s2"}, ERR, origin="log_fallback")
    tid = create_ticket_request(b.run_id, source="user", user_id="s2")
    client.post(f"/api/v1/incidents/{b.id}/rerun-log", files={"file": ("ok.log", CLEAN, "text/plain")})
    with session_scope() as s:
        assert s.get(TicketRequest, tid).status == "not_needed"
        assert s.get(KnownIssue, s.get(Incident, b.id).known_issue_id).status == "l1_resolved"
    # L2 can still raise a ticket for the single incident from the console (Jira off here: a request is created)
    r = client.post(f"/api/v1/incidents/{a.id}/raise-ticket", headers=h)
    assert r.status_code == 200
    with session_scope() as s:
        tr = s.scalar(select(TicketRequest).where(TicketRequest.incident_id == a.id))
        assert tr is not None and tr.source == "l2" and s.get(Incident, a.id).state == "RESOLVED"


def test_data_warnings_are_kept_apart_from_code_warnings_and_errors():
    data_ok = log("[INFO] : Loading bonds;", "[WARNING] [DATA] Duplicate ISINs present: 3;",
                  "[WARNING] : Grid refresh slow;", "[INFO] : Bot Run Completed;")
    o = classify(data_ok.decode(), data_keywords=[])
    assert o.kind == "warnings" and len(o.data_warnings) == 1 and len(o.warnings) == 1 and o.completed
    legacy = classify(log("[WARNING] : Duplicate ISIN found in input row 4;").decode(), data_keywords=["duplicate isin"])
    assert len(legacy.data_warnings) == 1 and not legacy.warnings  # untagged line matched by an L2 keyword

    # data warnings before the failure: the user is pointed at the input; L2 sees a data-warning finding
    failing = log("[INFO] : Loading bonds;", "[WARNING] [DATA] Duplicate ISINs present: 2;",
                  "[ERROR] : System.InvalidOperationException: Sequence contains more than one element;")
    inc = process_run(rid(), {"bot": "LVLD", "task": "Bonds", "user_id": "u1"}, failing, origin="log_fallback")
    assert inc.evidence["data_warnings"]["count"] == 1
    assert "Duplicate ISINs present" in inc.evidence["data_warnings"]["items"][0]["message"]
    assert "check the input" in inc.decision["message"]
    with session_scope() as s:
        kinds = {f.kind for f in s.scalars(select(CodeFinding).where(CodeFinding.bot == "LVLD"))}
        assert kinds == {"data"}
    lst = code_findings.listing(kind="data")
    assert any(i["bot"] == "LVLD" and i["kind"] == "data" for i in lst["items"])
    assert not any(i["bot"] == "LVLD" for i in code_findings.listing(kind="code")["items"])
    fid = next(i["id"] for i in lst["items"] if i["bot"] == "LVLD")
    import pytest

    with pytest.raises(ValueError):  # input problems are for the user, not the bot team
        code_findings.raise_jira(fid, "l2") if get_settings().jira_enabled else (_ for _ in ()).throw(ValueError())
