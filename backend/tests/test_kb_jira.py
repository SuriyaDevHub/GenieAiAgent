"""Knowledge base from Jira epics: batched import, fix evidence in comments, tiers, review, AI extraction."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from genie_ai.contracts import ChatReply, IntegrationError
from genie_ai.kb.extract import Comment, find_fix

FAKE_ISIN = "US0378331005"


def _issue(key, summary, comments, total=None, status="Resolved", extra=None):
    return {"key": key, "fields": {
        "summary": summary, "description": "Bot stopped.", "status": {"name": status},
        "resolution": {"name": "Done"}, "created": "2026-02-01T10:00:00.000+0000",
        "resolutiondate": "2026-02-03T10:00:00.000+0000", "components": [],
        "assignee": {"key": "l2a"}, "reporter": {"key": "biz1"},
        "comment": {"comments": comments, "total": total if total is not None else len(comments)},
        **(extra or {})}}


def _c(body, who="biz1", at="2026-02-02T10:00:00.000+0000"):
    return {"body": body, "author": {"key": who}, "created": at}


TICKETS = [
    _issue("GIAT-10", "IM - DMDS Bond Set-up fails at ICON login", [
        _c("any update on this?"),
        _c(f"Root cause: ICON session timed out for {FAKE_ISIN}. Restarted the ICON service and re-ran the task, "
           "it completed successfully.", who="l2a", at="2026-02-03T09:00:00.000+0000"),
        _c("thanks"),
    ]),
    _issue("GIAT-11", "IM MF Task - Pricing API 503", [_c("please check")],
           extra={"customfield_900": "Waited for the Pricing API recovery, then reran the task"}),
    _issue("GIAT-12", "IM task stuck on window", [_c("following up")], total=3),
    _issue("GIAT-13", "Accounts SSI exchange account creation failed", [_c("Fixed by updating config")]),
]
MORE_COMMENTS = {"GIAT-12": [_c("following up"), _c("any update?"),
                             _c("Looked at it with the bot team: the window title is different after the upgrade of the app.", who="l2a")]}


class FakeJira:
    calls: list = []

    def search_page(self, jql, fields="", start_at=0, max_results=50, expand=""):
        FakeJira.calls.append((jql, start_at, max_results))
        assert jql.startswith("project = GIAT AND ") or jql.startswith("key = "), jql  # epics' own project
        jql = jql.removeprefix("project = GIAT AND ")
        if jql.startswith('issuetype = Epic AND "Epic Name" = "GIAT 2026 Q1 - Prod Issues"'):
            return {"issues": [{"key": "GIAT-1", "fields": {"summary": "Q1 epic"}}], "total": 1}
        if jql.startswith('issuetype = Epic AND "Epic Name"'):
            raise IntegrationError("Jira returned HTTP 400: Field 'Epic Name' does not exist")
        if jql.startswith("issuetype = Epic AND summary ~"):
            name = jql.split("~", 1)[1].strip().strip('"')
            return {"issues": [{"key": "GIAT-2", "fields": {"summary": name}}], "total": 1}
        assert jql.startswith('"Epic Link" in (GIAT-1, GIAT-2)'), jql
        return {"issues": TICKETS[start_at:start_at + max_results], "total": len(TICKETS), "startAt": start_at}

    def issue_comments(self, key, start_at=0, max_results=100):
        items = MORE_COMMENTS[key]
        return {"comments": items[start_at:start_at + max_results], "total": len(items)}


def _wait(c, job_id):
    for _ in range(200):
        job = c.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job timeout")


@pytest.fixture
def jira(monkeypatch):
    from genie_ai.config import get_settings
    from genie_ai.kb import jira_source

    monkeypatch.setenv("GENIE_KB_JIRA_RESOLUTION_FIELD", "customfield_900")
    monkeypatch.setenv("GENIE_KB_JIRA_PAGE_SIZE", "2")
    get_settings.cache_clear()
    monkeypatch.setattr(jira_source, "_client", lambda: FakeJira())
    FakeJira.calls = []
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def test_comment_scoring_picks_the_real_fix():
    comments = [Comment(1, "Any update please?"), Comment(2, "Gentle reminder"),
                Comment(3, "Issue was due to an expired certificate. Renewed it and reran, working now.",
                        role="assignee"),
                Comment(4, "This issue was transitioned automatically by Jira automation")]
    fix = find_fix(comments, root_cause_field="", resolution_field="", resolved_at="", min_score=3)
    assert fix.tier == "B" and "Renewed" in fix.resolution and fix.evidence[0]["n"] == 3
    assert comments[0].score < 0 and "automation" in comments[3].labels
    assert find_fix([Comment(1, "any update?")], root_cause_field="", resolution_field="", resolved_at="",
                    min_score=3).tier == "C"
    field = find_fix(comments, root_cause_field="", resolution_field="Restarted the bot service",
                     resolved_at="", min_score=3)
    assert field.tier == "A" and field.fix_source == "field"
    assert find_fix([], root_cause_field="", resolution_field="N/A", resolved_at="", min_score=3).tier == "C"


def test_jira_epic_import_review_and_ai(jira, monkeypatch):
    from genie_ai.api.main import create_app
    from genie_ai.auth import allowed
    from genie_ai.kb import extract as fix_extract

    body = {"epic_names": ["GIAT 2026 Q1 - Prod Issues", "GIAT 2026 Q2 - Prod Issues"], "summary_text": "IM",
            "extra_jql": "", "max_comments": 0, "project_key": "giat"}
    with TestClient(create_app()) as c:
        chk = c.post("/api/v1/kb/jira/check", json=body).json()
        assert [e["key"] for e in chk["epics"]] == ["GIAT-1", "GIAT-2"]
        assert [e["found_by"] for e in chk["epics"]] == ["epic_name", "summary"]
        assert chk["tickets_in_epics"] == 4

        assert chk["jql"].startswith('project = GIAT AND "Epic Link" in (GIAT-1, GIAT-2)')
        assert c.post("/api/v1/kb/jira/check", json={**body, "project_key": "GIAT OR 1=1"}).status_code == 400
        bad = c.post("/api/v1/kb/jira/check", json={**body, "extra_jql": "status = Done ORDER BY key"})
        assert bad.status_code == 400 and "ORDER BY" in bad.json()["detail"]

        job = _wait(c, c.post("/api/v1/kb/jira/import", json=body).json()["job_id"])
        assert job["status"] == "succeeded", job
        r = job["result"]
        assert r["documents"] == 3  # GIAT-13 (no "IM" in the summary) is not imported
        assert r["tiers"] == {"B": 1, "A": 1, "C": 1}
        assert r["included"] == 2  # Tier C (no fix found) is excluded
        starts = [s for (q, s, n) in FakeJira.calls if q.startswith('project = GIAT AND "Epic Link"') and n == 2]
        assert starts == [0, 2]  # read in batches of 2

        rv = c.get("/api/v1/kb/review?q=GIAT&limit=100").json()
        by_key = {d["jira_key"]: d for d in rv["items"]}
        g10 = by_key["GIAT-10"]
        assert g10["tier"] == "B" and g10["review_status"] == "pending" and g10["fix_source"] == "comment"
        assert "Restarted the ICON service" in g10["resolution"] and g10["evidence"][0]["n"] == 2
        assert FAKE_ISIN not in json.dumps(rv)  # masked everywhere, comments included
        assert by_key["GIAT-11"]["tier"] == "A" and by_key["GIAT-11"]["fix_source"] == "field"
        assert len(by_key["GIAT-12"]["comments"]) == 3  # all comments fetched page by page

        # Tier B fixes are only for L2: search marks them as unverified
        c.post("/api/v1/kb/index/build", json={})
        assert allowed("admin", "GET", "/kb/review") and allowed("admin", "POST", "/kb/documents/5/review")
        assert not allowed("viewer", "GET", "/kb/review") and not allowed("admin", "POST", "/kb/jira/import")

        # approve with an edit – personal data typed by the reviewer is masked
        ok = c.post(f"/api/v1/kb/documents/{g10['id']}/review",
                    json={"action": "approve", "resolution": "Restart ICON service for jane.doe@example.com, rerun"})
        assert ok.status_code == 200, ok.text
        d = ok.json()
        assert d["tier"] == "A" and d["review_status"] == "approved" and d["fix_source"] == "reviewer"
        assert "jane.doe@example.com" not in d["resolution"]
        assert c.post(f"/api/v1/kb/documents/{by_key['GIAT-12']['id']}/review",
                      json={"action": "approve"}).status_code == 400  # nothing to approve yet

        # AI extraction (fake model): structured answer; the Tier C ticket cites comment 3
        class FakeChat:
            def __init__(self, settings):
                pass

            def complete(self, system, user, *, max_tokens, temperature, json_mode):
                assert FAKE_ISIN not in user and system == fix_extract.SYSTEM and "[D]" in user
                import re as _re
                parts = _re.split(r'<ticket id="(\d+)">', user)[1:]
                assert 1 <= len(parts) // 2 <= fix_extract.BATCH  # several tickets per call
                out = []
                for n, body in zip(parts[::2], parts[1::2], strict=True):
                    if "window title is different" in body:
                        out.append({"id": int(n),
                            "problem": "IM bot cannot find the ICON window", "symptoms": ["Window not found"],
                            "confirmed_rca": "Window title changed after the app upgrade", "rca_status": "confirmed",
                            "suspected_rca": ["ICON slow to open"], "resolution_steps": ["Update the window selector"],
                            "evidence": [{"ref": 3, "type": "CONFIRMED_RCA", "statement": "window title is different"},
                                         {"ref": 99, "type": "RESOLUTION", "statement": "made up"}],
                            "confidence": 0.8})
                    else:
                        out.append({"id": int(n), "problem": "something", "rca_status": "confirmed",
                                    "confirmed_rca": "a guess without evidence", "confidence": 0.4})
                return ChatReply(json.dumps({"tickets": out}), 300, 40)

        monkeypatch.setenv("GENIE_LLM_PROVIDER", "openai")
        monkeypatch.setenv("GENIE_KB_AI_EXTRACT_MAX_DOCS", "200")
        from genie_ai.config import get_settings
        get_settings.cache_clear()
        monkeypatch.setattr(fix_extract, "ChatClient", FakeChat)
        est = c.post("/api/v1/kb/ai-extract/estimate", json={}).json()
        assert est["tickets"] >= 1 and est["est_cost_usd_max"] > 0
        job = _wait(c, c.post("/api/v1/kb/ai-extract", json={}).json()["job_id"])
        assert job["status"] == "succeeded", job
        assert job["result"]["fix_found"] >= 1
        g12 = {x["jira_key"]: x for x in c.get("/api/v1/kb/review?q=GIAT&limit=100").json()["items"]}["GIAT-12"]
        assert g12["tier"] == "B" and g12["fix_source"] == "ai" and g12["included"] is True
        from genie_ai.db import KbDocument, session_scope
        with session_scope() as s:
            ex = s.get(KbDocument, g12["id"]).extraction
            others = [s.get(KbDocument, x["id"]).extraction or {} for k, x in by_key.items() if k != "GIAT-12"]
        assert ex["source"] == "ai" and ex["rca_status"] == "confirmed"
        assert [e["where"] for e in ex["evidence"]] == ["comment 3"]  # evidence that does not exist is dropped
        assert not any(o.get("source") == "ai" and o.get("rca_status") == "confirmed" for o in others)  # no cited statement
        assert c.post("/api/v1/kb/ai-extract/estimate", json={}).json()["tickets"] == 0  # never paid twice
        one = c.post("/api/v1/kb/ai-extract/estimate", json={"doc_ids": [g12["id"]], "force": True}).json()
        assert one["tickets"] == 1  # per ticket, forced: re-read on purpose

        # refresh from Jira keeps the approval and the AI result
        imp_id = r["import_id"]
        job = _wait(c, c.post(f"/api/v1/kb/imports/{imp_id}/refresh").json()["job_id"])
        assert job["status"] == "succeeded", job
        again = {x["jira_key"]: x for x in c.get("/api/v1/kb/review?q=GIAT&limit=100").json()["items"]}
        assert again["GIAT-10"]["review_status"] == "approved" and again["GIAT-10"]["tier"] == "A"
        assert again["GIAT-12"]["fix_source"] == "ai"

        # incremental sync: only what changed since the last sync (with a day of overlap)
        FakeJira.calls = []
        job = _wait(c, c.post(f"/api/v1/kb/imports/{imp_id}/sync", json={}).json()["job_id"])
        assert job["status"] == "succeeded", job
        assert any("updated >=" in q for (q, _, _) in FakeJira.calls)
        assert "articles" in job["result"] or job["result"]["new"] == 0

        # reject removes it from the index
        rej = c.post(f"/api/v1/kb/documents/{again['GIAT-12']['id']}/review", json={"action": "reject"}).json()
        assert rej["included"] is False and rej["exclude_reason"] == "rejected by reviewer"


def test_unverified_fix_never_reaches_the_user():
    from genie_ai.triage.engine import _verified_only

    hit = {"tier": "B", "text": "Summary: x\nError: y\nRoot cause: z\nResolution: restart the server"}
    assert "restart" not in _verified_only(hit) and "Error: y" in _verified_only(hit)
    assert "restart" in _verified_only({**hit, "tier": "A"})
