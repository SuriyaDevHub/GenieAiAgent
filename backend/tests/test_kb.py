import time

import pytest
from fastapi.testclient import TestClient

from genie_ai.kb.extract import clean_jira_markup

CSV = (
    "Issue key,Summary,Status,Description,Root Cause,Resolution Notes,Comment,Comment\n"
    'GEN-1,IM PROD fails couldnt find window for US0378331005,Resolved,"{code}TestStack.White.AutomationException: '
    "Couldn't find window ICON{code} for US0378331005 user [~jdoe]\",ICON slow to open,"
    "Increase wait and rerun,first,last\n"
    "GEN-2,Pricing API 503,Closed,System.Net.WebException: (503) Server Unavailable,"
    "Pricing API outage,Waited for API recovery then rerun,,\n"
    "GEN-3,Question about access,Open,How do I get access,,,,\n"
    "GEN-1,duplicate row,Resolved,dup,dup cause,dup fix,,\n"
)


def test_clean_markup():
    out = clean_jira_markup("{color:red}*Error*{color} [~jdoe] see [link|http://x] {code}a.b(){code}")
    assert "{color" not in out and "<PERSON>" in out and "a.b()" in out and "http" not in out


def _wait(c, job_id):
    for _ in range(200):
        j = c.get(f"/api/v1/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError("job timeout")


def test_end_to_end_kb_flow():
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        assert c.get("/api/v1/health/live").json()["status"] == "ok"
        imp = c.post("/api/v1/kb/imports", files={"file": ("jira.csv", CSV.encode(), "text/csv")}).json()
        assert imp["row_count"] == 4
        assert imp["mapping"]["key"] == ["Issue key"]
        assert len(imp["mapping"]["comments"]) == 2

        prev = c.get(f"/api/v1/kb/imports/{imp['id']}/preview").json()
        first = prev["documents"][0]
        assert "US0378331005" not in first["masked_text"] and "<ISIN_1>" in first["masked_text"]

        job = _wait(c, c.post(f"/api/v1/kb/imports/{imp['id']}/process").json()["job_id"])
        assert job["status"] == "succeeded", job
        stats = job["result"]
        assert stats["documents"] == 3 and stats["included"] == 2 and stats["duplicates_in_file"] == 1

        # Processing groups the tickets into knowledge articles (one per problem) and indexes their cards.
        assert stats["articles"]["tickets"] >= 2, stats
        # "How do I get access" teaches nothing: the value filter leaves it out, L2 can bring it back
        f = c.get("/api/v1/kb/filtered").json()
        assert [x["jira_key"] for x in f["items"]] == ["GEN-3"] and f["items"][0]["reason"] == "a 'how do I' question"
        back = c.post(f"/api/v1/kb/documents/{f['items'][0]['id']}/keep", json={"keep": True}).json()
        assert back["included"] is False or "not useful" not in back["exclude_reason"]
        assert c.get("/api/v1/kb/filtered").json()["items"][0]["kept"] is True
        job = _wait(c, c.post("/api/v1/kb/index/build", json={}).json()["job_id"])
        assert job["status"] == "succeeded", job
        assert c.post("/api/v1/kb/index/estimate", json={}).json()["to_embed"] == 0  # cached

        res = c.post("/api/v1/kb/search", json={"text": "Pricing API 503 Server Unavailable"}).json()
        top = res["results"][0]
        assert top["jira_key"].startswith("KB-") and "GEN-2" in top["group_members"]

        lab = c.post("/api/v1/lab/analyse", json={"text": c.get("/api/v1/lab/sample").json()["text"]}).json()
        assert lab["runs"][0]["groups"][0]["occurrences"] == 2
        assert lab["leak_findings"] == []


def test_index_snapshot_upload_and_restore():
    import shutil
    from pathlib import Path

    from genie_ai.api.main import create_app
    from genie_ai.config import get_settings
    from genie_ai.connectors.storage import get_store
    from genie_ai.db import IndexVersion, session_scope
    from genie_ai.kb import service, snapshot
    from genie_ai.kb.vector_index import active_index

    with TestClient(create_app()) as c:
        c.post("/api/v1/kb/imports", files={"file": ("jira2.csv", CSV.encode(), "text/csv")})
        job = _wait(c, c.post("/api/v1/kb/index/build", json={}).json()["job_id"])
        assert job["status"] == "succeeded", job
        v = job["result"]["version"]
        assert job["result"]["snapshot"]["status"] == "uploaded"
        store = get_store(get_settings())
        assert store.exists(f"faiss/v{v}/index.faiss") and store.exists(f"faiss/v{v}/manifest.json")
        listed = {x["version"]: x for x in c.get("/api/v1/kb/index/versions").json()["items"]}
        assert listed[v]["snapshot"] is True

        # server rebuilt: local files gone -> restored from the snapshot at startup, no embedding calls
        with session_scope() as s:
            local = s.get(IndexVersion, v).path
        shutil.rmtree(local)
        active_index.clear()
        service.load_active_index()
        assert active_index.version == v and active_index.size > 0

        # a tampered snapshot is refused (checksum recorded in SQL)
        shutil.rmtree(local)
        store.put(f"faiss/v{v}/index.faiss", b"not an index", content_type="application/octet-stream")
        with pytest.raises(service.KbError, match="could not be restored"):
            service.activate_version(v, "tester")
        assert c.post(f"/api/v1/kb/index/versions/{v}/snapshot").status_code == 502  # nothing local to upload
        assert not snapshot.local_ok(Path(local), "x")


def test_index_loads_from_any_start_folder_and_heals_itself():
    """Restart from another folder / with a relative stored path, and a failed load that is retried."""
    from genie_ai.api.main import create_app
    from genie_ai.db import IndexVersion, session_scope
    from genie_ai.kb import service
    from genie_ai.kb.vector_index import active_index

    with TestClient(create_app()) as c:
        c.post("/api/v1/kb/imports", files={"file": ("jira3.csv", CSV.encode(), "text/csv")})
        v = _wait(c, c.post("/api/v1/kb/index/build", json={}).json()["job_id"])["result"]["version"]
        with session_scope() as s:  # the path an older copy stored, relative to another start folder
            s.get(IndexVersion, v).path = f"./data/index/v{v}"
        active_index.clear()
        assert service.load_active_index()["state"] == "loaded" and active_index.version == v

        with session_scope() as s:
            good = s.get(IndexVersion, v).checksum
            s.get(IndexVersion, v).checksum = "0" * 64  # simulate a load that fails (e.g. files not restorable yet)
        active_index.clear()
        st = service.load_active_index()
        assert st["state"] == "failed" and "not loaded" in st["reason"]
        assert c.get("/api/v1/meta").json()["index_status"]["state"] == "failed"
        with session_scope() as s:
            s.get(IndexVersion, v).checksum = good
        assert c.post("/api/v1/kb/index/reload").json()["state"] == "loaded"
        assert service.ensure_index_loaded()
