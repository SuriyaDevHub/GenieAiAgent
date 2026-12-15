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
