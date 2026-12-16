"""Incident search by number / known issue / Jira key, and the L2 log download."""

from genie_ai.auth import allowed
from genie_ai.config import get_settings
from genie_ai.connectors.storage import get_store
from genie_ai.db import KnownIssue, TicketRequest, session_scope
from genie_ai.intake.processor import process_run
from tests.test_triage import log, rid

ERR = log("[INFO] : Opening ICON;", "[ERROR] : System.TimeoutException: Search-and-log test timeout;")
KEY = "SEARCH_TEST/SRCH/Task A/2026/December/90000001_Log_16Dec2026 10.12.03_AM.txt"


def _ids(client, q):
    r = client.get("/api/v1/incidents", params={"q": q, "limit": 100})
    assert r.status_code == 200
    return {i["id"] for i in r.json()["items"]}


def test_search_by_number_known_issue_and_jira_key(client):
    inc = process_run(rid(), {"bot": "SRCH", "task": "Task A", "user_id": "90000001"}, ERR, origin="log_fallback")
    other = process_run(rid(), {"bot": "SRCH", "task": "Task B", "user_id": "90000002"}, ERR, origin="log_fallback")
    for q in (str(inc.id), f"#{inc.id}", f"INC-{inc.id}", f"inc {inc.id}"):
        assert inc.id in _ids(client, q), q
    first = client.get("/api/v1/incidents", params={"q": str(inc.id)}).json()["items"][0]
    assert first["id"] == inc.id  # exact number first, even when newer incidents also contain the digits
    assert client.get("/api/v1/incidents/lookup", params={"q": f"#{inc.id}"}).json() == {"incident_id": inc.id}
    assert client.get("/api/v1/incidents/lookup", params={"q": "timeout"}).json() == {"incident_id": None}
    with session_scope() as s:
        ki = KnownIssue(bot="SRCH", match_kind="error", match_key="srch-key", title="t", status="confirmed", jira_key="SRCH-7",
                        previous_keys=["SRCH-3"])
        s.add(ki)
        s.flush()
        s.get(type(inc), other.id).known_issue_id = ki.id
        s.add(TicketRequest(incident_id=inc.id, run_id=inc.run_id, status="raised", jira_key="SRCH-9"))
        ki_id = ki.id
    assert _ids(client, "srch-9") == {inc.id}            # own ticket, any case
    assert other.id in _ids(client, "SRCH-7")            # known issue's ticket
    assert other.id in _ids(client, "SRCH-3")            # earlier ticket of a regression
    assert other.id in _ids(client, f"KI-{ki_id}")


def test_log_download_for_l2_only_and_audited(client):
    store = get_store(get_settings())
    store.put(KEY, b"10:12:03 [ERROR] original line for 90000001\n", "text/plain")
    inc = process_run(rid(), {"bot": "SRCH", "task": "Task A", "user_id": "90000001"}, ERR, origin="log_fallback",
                      source_key=KEY)
    d = client.get(f"/api/v1/incidents/{inc.id}").json()
    assert d["log_available"] is True and "source_key" not in (d["run"] or {})
    r = client.get(f"/api/v1/incidents/{inc.id}/log")
    assert r.status_code == 200 and b"original line" in r.content
    assert "90000001_Log_16Dec2026" in r.headers["content-disposition"] and r.headers["cache-control"] == "no-store"
    audit = client.get("/api/v1/audit").json()
    assert any(a["action"] == "incident.log_downloaded" and str(a["entity_id"]) == str(inc.id) for a in audit)
    # replays keep no original log
    rep = process_run(rid(), {"bot": "SRCH", "task": "Task A"}, ERR, origin="replay", source_key="upload.txt")
    assert client.get(f"/api/v1/incidents/{rep.id}").json()["log_available"] is False
    assert client.get(f"/api/v1/incidents/{rep.id}/log").status_code == 404
    # a log that is gone from storage: clear message, no path
    gone = process_run(rid(), {"bot": "SRCH", "task": "Task A", "user_id": "90000001"}, ERR, origin="log_fallback",
                       source_key="SEARCH_TEST/SRCH/Task A/2026/December/missing.txt")
    r = client.get(f"/api/v1/incidents/{gone.id}/log")
    assert r.status_code == 502 and "SEARCH_TEST" not in r.text
    assert allowed("admin", "GET", f"/incidents/{inc.id}/log") and not allowed("viewer", "GET", f"/incidents/{inc.id}/log")
    assert allowed("viewer", "GET", "/incidents/lookup")
