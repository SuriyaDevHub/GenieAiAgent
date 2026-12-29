"""Admin → Database: managers only, PROD view-only, safeguards on every change."""

import pytest

from genie_ai import dbadmin
from genie_ai.config import get_settings
from genie_ai.db import AuditLog, session_scope


def test_browse_tables_and_rows(client):
    t = client.get("/api/v1/admin/db/tables").json()
    names = {x["name"]: x for x in t["tables"]}
    assert "incidents" in names and t["writable"] is True
    assert names["audit_log"]["read_only"] and names["incidents"]["warning"]
    tr = {c["name"] for c in names["ticket_requests"]["columns"]}
    assert "comments_raw" not in tr and "comments_masked" in tr  # raw text never shown
    assert "token_hash" not in {c["name"] for c in names["user_sessions"]["columns"]}
    r = client.get("/api/v1/admin/db/tables/audit_log/rows", params={"limit": 5})
    assert r.status_code == 200 and r.json()["total"] >= 0
    assert client.get("/api/v1/admin/db/tables/nope/rows").status_code == 400


def test_insert_edit_delete_with_reason_and_audit(client):
    base = "/api/v1/admin/db/tables/exception_glossary/rows"
    assert client.post(base, json={"values": {"name": "DbAdminTestException"}, "reason": ""}).status_code == 400
    r = client.post(base, json={"values": {"name": "DbAdminTestException", "meaning": "test row"},
                                "reason": "manual test row"})
    assert r.status_code == 200, r.text
    key = r.json()["key"]
    r = client.put(f"{base}/{key}", json={"values": {"meaning": "changed by test"}, "reason": "fix the text"})
    assert r.status_code == 200 and r.json()["changed"] == ["meaning"]
    assert client.get(f"{base}/{key}").json()["row"]["meaning"] == "changed by test"
    assert client.put(f"{base}/{key}", json={"values": {"id": 999}, "reason": "change key"}).status_code == 400
    assert client.post(f"{base}/{key}/delete", json={"reason": "remove test row"}).status_code == 200
    with session_scope() as s:
        acts = {a.action for a in s.query(AuditLog).filter(AuditLog.entity == "exception_glossary",
                                                           AuditLog.entity_id == str(key))}
    assert {"db.insert", "db.update", "db.delete"} <= acts


def test_types_allowed_values_read_only_and_dependents(client):
    with pytest.raises(dbadmin.DbAdminError, match="must be one of"):
        dbadmin._convert(dbadmin._table("incidents"), dbadmin._table("incidents").c.state, "WHATEVER")
    with pytest.raises(dbadmin.DbAdminError, match="not a valid int"):
        dbadmin._convert(dbadmin._table("incidents"), dbadmin._table("incidents").c.tokens_in, "abc")
    r = client.post("/api/v1/admin/db/tables/audit_log/rows", json={"values": {"actor": "x"}, "reason": "try it"})
    assert r.status_code == 400 and "insert-only" in r.json()["detail"]
    # a KB import with documents cannot be deleted while they point at it
    from genie_ai.db import KbDocument, KbImport

    with session_scope() as s:
        imp = KbImport(filename="dep.csv", uploaded_by="t", row_count=1, columns=[], mapping={}, filters={},
                       status="processed", source="csv", stats={})
        s.add(imp)
        s.flush()
        s.add(KbDocument(import_id=imp.id, jira_key="DEP-1", masked_text="x", text_hash="dep1"))
        iid = imp.id
    r = client.post(f"/api/v1/admin/db/tables/kb_imports/rows/{iid}/delete", json={"reason": "cleanup test"})
    assert r.status_code == 400 and "kb_documents.import_id" in r.json()["detail"]
    with session_scope() as s:  # tests share one database: leave nothing for the index tests
        s.query(KbDocument).filter_by(jira_key="DEP-1").delete()
        s.query(KbImport).filter_by(id=iid).delete()


def test_prod_is_view_only(client, monkeypatch):
    monkeypatch.setenv("GENIE_ENV", "prod")
    get_settings.cache_clear()
    try:
        assert dbadmin.tables()["writable"] is False
        with pytest.raises(dbadmin.DbAdminError, match="view-only"):
            dbadmin.insert_row("exception_glossary", {"name": "X"}, "t", "a reason")
        assert dbadmin.rows("incidents", limit=1)["total"] >= 0
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_bulk_delete_preview_linked_rows_csv_and_audit(client):
    from genie_ai.db import Incident, Run, TicketRequest

    with session_scope() as s:
        for n in range(3):
            rid = f"bulkdel-run-{n}"
            s.add(Run(run_id=rid, bot="BDX", user_id=f"452000{n}"))
            s.flush()
            inc = Incident(run_id=rid, bot="BDX", signature=f"bdx{n}", category="UNKNOWN", state="NEW", source="ai")
            s.add(inc)
            s.flush()
            if n == 0:
                s.add(TicketRequest(incident_id=inc.id, run_id=rid, user_id="4520000", status="PENDING"))
    sel = {"all": True, "filters": {"bot": "BDX"}}
    p = client.post("/api/v1/admin/db/tables/runs/bulk/preview", json=sel).json()
    assert p["rows"] == 3 and {x["table"]: x["rows"] for x in p["linked"]} == {"incidents": 3, "ticket_requests": 1}
    csv_ = client.post("/api/v1/admin/db/tables/runs/bulk/export.csv", json=sel).text
    assert csv_.count("bulkdel-run-") == 3
    bad = client.post("/api/v1/admin/db/tables/runs/bulk/delete", json={**sel, "reason": "clean test data", "confirm": "run"})
    assert bad.status_code == 400 and "Type the table name" in bad.json()["detail"]
    stop = client.post("/api/v1/admin/db/tables/runs/bulk/delete",
                       json={**sel, "reason": "clean test data", "confirm": "runs", "linked": False})
    assert stop.status_code == 400 and "point at these rows" in stop.json()["detail"]
    r = client.post("/api/v1/admin/db/tables/runs/bulk/delete", json={**sel, "reason": "clean test data", "confirm": "runs"})
    assert r.status_code == 200, r.text
    assert r.json() == {"deleted": 3, "linked": {"ticket_requests": 1, "incidents": 3}}
    with session_scope() as s:
        assert not s.query(Run).filter_by(bot="BDX").count() and not s.query(Incident).filter_by(bot="BDX").count()
        a = s.query(AuditLog).filter_by(action="db.bulk_delete").order_by(AuditLog.id.desc()).first()
        assert len(a.details["keys"]) == 3
    assert client.post("/api/v1/admin/db/tables/audit_log/bulk/preview", json={"all": True}).status_code == 400


def test_bulk_delete_ticked_rows_and_preset(client):
    from genie_ai.db import Run

    with session_scope() as s:
        s.add_all([Run(run_id="bulktick-1", bot="BDY", user_id="4529999"), Run(run_id="bulktick-2", bot="BDY", user_id="9000001")])
    r = client.post("/api/v1/admin/db/tables/runs/bulk/delete",
                    json={"keys": ["bulktick-2"], "reason": "one ticked row", "confirm": "runs"}).json()
    assert r["deleted"] == 1
    assert any(p["key"] == "test_users" for p in client.get("/api/v1/admin/db/presets").json()["items"])
    p = client.post("/api/v1/admin/db/tables/runs/bulk/preview", json={"preset": "test_users"}).json()
    assert p["rows"] >= 1 and "bulktick-1" in p["sample"]
    client.post("/api/v1/admin/db/tables/runs/bulk/delete", json={"preset": "test_users", "reason": "clear test users", "confirm": "runs"})
    with session_scope() as s:
        assert not s.query(Run).filter_by(run_id="bulktick-1").count()
