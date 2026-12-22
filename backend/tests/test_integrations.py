"""W5: Jira tickets, duplicate linking, status sync and email from the shared mailbox (mocked Jira + EWS)."""

import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from genie_ai.config import Settings, get_settings
from genie_ai.connectors.http import set_test_transport
from genie_ai.connectors.storage import get_store
from genie_ai.contracts import IntegrationError
from genie_ai.db import Incident, KnownIssue, Notification, TicketRequest, session_scope
from genie_ai.intake.followup import create_ticket_request
from genie_ai.intake.processor import process_run
from genie_ai.integrations.worker import worker
from tests.test_triage import log, rid


class FakeServices:
    def __init__(self):
        self.calls: list[tuple[str, str, object]] = []
        self.next_key = 1
        self.issues: dict[str, dict] = {}  # key -> fields for /search
        self.fail_create = 0
        self.mail: list[dict] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path, body = req.url.path, req.content
        data = json.loads(body) if body and req.headers.get("content-type", "").startswith("application/json") else None
        self.calls.append((req.method, path, data))
        if path.startswith("/rest/api/2/"):
            assert req.headers["authorization"] == "Bearer jira-pat"
        if path == "/rest/api/2/issue" and req.method == "POST":
            if self.fail_create:
                self.fail_create -= 1
                key = f"GEN-{self.next_key}"  # created, but the response is lost
                self.next_key += 1
                self.issues[key] = {"labels": data["fields"]["labels"], "description": data["fields"]["description"]}
                return httpx.Response(500)
            key = f"GEN-{self.next_key}"
            self.next_key += 1
            self.issues[key] = {"labels": data["fields"]["labels"], "description": data["fields"]["description"],
                                "summary": data["fields"].get("summary", "")}
            return httpx.Response(201, json={"key": key})
        if path.endswith("/comment"):
            return httpx.Response(201, json={})
        if req.method == "PUT" and path.startswith("/rest/api/2/issue/"):
            self.issues[path.rsplit("/", 1)[1]].update(data["fields"])
            return httpx.Response(204)
        if path == "/rest/api/2/search":
            jql = req.url.params["jql"]
            ref = re.search(r'Genie reference: ([^"\\]+)', jql)
            if ref:
                return httpx.Response(200, json={"issues": [{"key": k} for k, v in self.issues.items()
                                                            if f"Genie reference: {ref.group(1)} " in v.get("description", "")]})
            one = re.fullmatch(r'key = "([^"]+)"', jql)
            if one:
                k = one.group(1)
                return httpx.Response(200, json={"issues": [{"key": k, "fields": {
                    "description": self.issues.get(k, {}).get("description", ""),
                    "summary": self.issues.get(k, {}).get("summary", "")}}]})
            if "labels" in jql:
                label = re.search(r'labels = "([^"]+)"', jql).group(1)
                return httpx.Response(200, json={"issues": [{"key": k} for k, v in self.issues.items()
                                                            if label in v.get("labels", [])]})
            keys = re.search(r"key in \(([^)]*)\)", jql).group(1).split(",")
            return httpx.Response(200, json={"issues": [{"key": k, "fields": self.issues[k]["fields"]}
                                                        for k in keys if "fields" in self.issues.get(k, {})]})
        if path == "/rest/api/2/myself":
            return httpx.Response(200, json={"name": "svc-genie"})
        if path == "/rest/api/2/project/GEN":
            return httpx.Response(200, json={"name": "Genie L2", "issueTypes": [{"name": "Bug"}]})
        return httpx.Response(404)


@pytest.fixture
def services(monkeypatch, tmp_path):
    users = tmp_path / "users.yaml"
    users.write_text("u1: {email: u1@allowed.test, name: User One}\nu2: real.user@company.test\n")
    env = {"JIRA_ENABLED": "true", "JIRA_BASE_URL": "https://jira.test", "JIRA_PROJECT_KEY": "GEN",
           "JIRA_PAT": "jira-pat", "NOTIFY_PROVIDER": "ews", "EWS_MAILBOX": "genie@allowed.test", "EWS_DOMAIN": "CORP",
           "EWS_USERNAME": "svc", "EWS_PASSWORD": "pw", "EWS_ENDPOINT": "https://mail.test/EWS/Exchange.asmx",
           "UAT_TEST_USERS": '["u1"]',
           "PROD_SUPPORT_EMAIL": "support@allowed.test", "DIRECTORY_PROVIDER": "static",
           "DIRECTORY_STATIC_FILE": str(users), "DIRECTORY_CACHE_HOURS": "0",
           "CONSOLE_BASE_URL": "https://genie-ai.test"}
    for k, v in env.items():
        monkeypatch.setenv(f"GENIE_{k}", v)
    get_settings.cache_clear()
    from genie_ai.connectors import ews_mail

    fake = FakeServices()
    monkeypatch.setattr(ews_mail, "send_mail", lambda to, subject, html, cc=None: fake.mail.append(
        {"subject": subject, "toRecipients": [{"emailAddress": {"address": a}} for a in to], "cc": cc or []}))
    with session_scope() as s:  # ticket requests left by other test files are not this test's business
        for t in s.scalars(select(TicketRequest).where(TicketRequest.status.in_(["pending", "failed"]))):
            t.status = "rejected"
    set_test_transport(httpx.MockTransport(fake))
    yield fake
    set_test_transport(None)
    monkeypatch.undo()
    get_settings.cache_clear()


def defect_log(tag: str) -> bytes:
    return log("[INFO] : Running Allocation step;",
               f"[ERROR] : System.InvalidOperationException: Sequence contains no elements {tag};",
               "   at Bot.Alloc.Pick() in C:\\src\\Alloc.cs:line 12;")


def notes(**where) -> list[Notification]:
    with session_scope() as s:
        q = select(Notification)
        for k, v in where.items():
            q = q.where(getattr(Notification, k) == v)
        rows = list(s.scalars(q))
        for r in rows:
            s.expunge(r)
        return rows


def ticket(run_id: str) -> TicketRequest:
    with session_scope() as s:
        t = s.scalar(select(TicketRequest).where(TicketRequest.run_id == run_id))
        s.expunge(t)
        return t


def as_uat(monkeypatch):
    """User emails are always off in DEV; these tests check user mail, so they run as UAT."""
    monkeypatch.setenv("GENIE_ENV", "uat")
    monkeypatch.setenv("GENIE_AUTH_MODE", "trusted_header")
    get_settings.cache_clear()


def test_ticket_created_linked_synced_and_users_told(services, monkeypatch):
    as_uat(monkeypatch)
    bot = "BOT_J1"
    first, second = rid(), rid()
    store = get_store(get_settings())
    raw = log("[INFO] : Booking ISIN US0378331005 for jane.doe@example.com;",
              "[ERROR] : System.InvalidOperationException: Sequence contains no elements for US0378331005 A;",
              "   at Bot.Alloc.Pick() in C:\\src\\Alloc.cs:line 12;")
    store.put(f"incidents/incoming/{first}/log.txt", raw)
    process_run(first, {"bot": bot, "user_id": "u1"}, raw, source_key=f"incidents/incoming/{first}/meta.json")
    create_ticket_request(first, source="user", user_id="u1",
                          comments="ISIN US0378331005 failed again, call me on john.roe@example.com")
    worker.run_once()
    t1 = ticket(first)
    assert t1.status == "raised" and t1.jira_key == "GEN-1"
    created = next(d for m, p, d in services.calls if p == "/rest/api/2/issue")
    f = created["fields"]
    assert f["summary"] == f"{bot} - The bot needs a fix" and f["project"] == {"key": "GEN"}
    assert f["labels"] == ["GENIE-AI-Support"]
    for h in ("Problem statement", "L1 Resolution Provided", "Users Affected", "Log File Path(s)",
              "L2 RCA", "L2 Resolution"):
        assert f"h3. {h}:" in f["description"]
    assert "|1|u1|1|" in f["description"]  # Users Affected: count, employee number, asked
    # D-16: the failed item's ISIN is real in Jira (log + comments); other personal data stays masked
    assert f["description"].count("US0378331005") >= 1 and "Log excerpt" not in f["description"]  # error line only
    assert "jane.doe@example.com" not in f["description"] and "john.roe@example.com" not in f["description"]
    assert "US0378331005" not in f["summary"]
    assert f"incidents/incoming/{first}/log.txt" not in f["description"]  # S3 names carry employee numbers
    with session_scope() as s:  # nothing unmasked was stored by the service
        inc = s.scalar(select(Incident).where(Incident.run_id == first))
        assert "US0378331005" not in json.dumps(inc.evidence) + inc.error_message
    assert "https://genie-ai.test/incidents/" in f["description"]
    subjects = [m["subject"] for m in services.mail]
    assert any(s.startswith("[TEST] [UAT] Ticket GEN-1 raised") for s in subjects)
    assert any("New Genie ticket GEN-1" in s for s in subjects)
    to = {m["subject"]: [r["emailAddress"]["address"] for r in m["toRecipients"]] for m in services.mail}
    assert next(v for k, v in to.items() if "Ticket GEN-1 raised" in k) == ["u1@allowed.test"]

    # same error, another user → added to GEN-1, no second ticket
    process_run(second, {"bot": bot, "user_id": "u2"}, raw)
    create_ticket_request(second, source="user", user_id="u2")
    worker.run_once()
    assert ticket(second).status == "linked" and ticket(second).jira_key == "GEN-1"
    assert sum(1 for m, p, _ in services.calls if p == "/rest/api/2/issue") == 1
    # same root cause → one known issue with one ticket; new runs reach Jira as a daily summary, not one comment per run
    assert not any(p == "/rest/api/2/issue/GEN-1/comment" for _, p, _ in services.calls)
    # the ticket's Users Affected / Log File Path(s) follow; L2's sections are kept
    from genie_ai.integrations import jira as jira_mod

    services.issues["GEN-1"]["description"] = services.issues["GEN-1"]["description"].replace(
        "h3. L2 RCA:\nTo be filled by L2", "h3. L2 RCA:\nLocked file on share")
    assert any(m == "PUT" and p == "/rest/api/2/issue/GEN-1" for m, p, _ in services.calls)  # done by the worker
    jira_mod.refresh_descriptions(force_key="GEN-1")  # again, after L2 edited: nothing of L2's is lost
    d1 = services.issues["GEN-1"]["description"]
    assert "|2|u1, u2|2|" in d1 and "Locked file on share" in d1  # both employee numbers listed
    from genie_ai import known_issues

    kis = [k for k in known_issues.listing() if k["jira_key"] == "GEN-1"]
    assert kis and kis[0]["status"] == "confirmed" and kis[0]["runs"] == 2 and kis[0]["users"] == 2
    linked = notes(dedupe_key=f"ticket_raised:{ticket(second).id}")[0]
    assert linked.status == "preview" and linked.recipients == [] and "not a UAT test user" in linked.error  # u2

    # Jira: assigned, then resolved → both users told, incidents marked
    services.issues["GEN-1"]["fields"] = {"status": {"name": "In Progress", "statusCategory": {"key": "indeterminate"}},
                                          "assignee": {"displayName": "L2 Engineer"}}
    worker.run_once(force_sync=True)
    assert len(notes(kind="ticket_assigned", ref="GEN-1")) == 2
    services.issues["GEN-1"]["fields"] = {"status": {"name": "Resolved", "statusCategory": {"key": "done"}},
                                          "assignee": {"displayName": "L2 Engineer"}, "resolution": {"name": "Fixed"}}
    worker.run_once(force_sync=True)
    # GEN-1 is a known issue's ticket: each user gets ONE email (fix text, then "fixed, please rerun")
    resolved = notes(kind="known_issue_resolved", ref="GEN-1")
    assert len(resolved) == 2 and sorted(n.status for n in resolved) == ["preview", "sent"]  # u2 is not a UAT tester
    assert not notes(kind="ticket_resolved", ref="GEN-1")
    team = notes(kind="known_issue_resolved_l2", ref="GEN-1")
    assert len(team) == 1 and team[0].status == "sent"  # Genie team always gets the closure
    with session_scope() as s:
        states = {i.run_id: i.state for i in s.scalars(select(Incident).where(Incident.run_id.in_([first, second])))}
    assert set(states.values()) == {"TICKET_RESOLVED"}
    worker.run_once(force_sync=True)
    assert len(notes(kind="known_issue_resolved", ref="GEN-1")) == 2  # told once
    assert len(notes(kind="known_issue_resolved_l2", ref="GEN-1")) == 1


def test_lost_create_response_does_not_create_twice(services):
    run_id = rid()
    process_run(run_id, {"bot": "BOT_J2", "user_id": "u1"}, defect_log("B"))
    create_ticket_request(run_id, source="user", user_id="u1")
    services.fail_create = 1
    worker.run_once()
    t = ticket(run_id)
    assert t.status == "pending" and t.jira_attempts == 1 and "HTTP 500" in t.jira_error
    worker.run_once()
    t = ticket(run_id)
    assert t.status == "raised" and t.jira_key == "GEN-1"
    assert sum(1 for m, p, _ in services.calls if p == "/rest/api/2/issue") == 1


def test_approve_mode_waits_for_l2(services, monkeypatch):
    monkeypatch.setenv("GENIE_JIRA_CREATE_MODE", "approve")
    get_settings.cache_clear()
    run_id = rid()
    process_run(run_id, {"bot": "BOT_J3", "user_id": "u1"}, defect_log("C"))
    tr = create_ticket_request(run_id, source="user", user_id="u1")
    worker.run_once()
    assert ticket(run_id).status == "pending"
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        r = c.post(f"/api/v1/ticket-requests/{tr}/jira").json()
        assert r["status"] == "raised"
        d = c.get(f"/api/v1/incidents/{ticket(run_id).incident_id}").json()
        assert d["ticket_request"]["jira_url"] == f"https://jira.test/browse/{r['jira_key']}"


def test_unattended_failure_and_outage_emails(services):
    run_id = rid()
    process_run(run_id, {"bot": "BOT_J4", "user_id": "u1", "mode": "unattended"}, defect_log("D"))
    kinds = {n.kind for n in notes(incident_id=ticket(run_id).incident_id)}
    assert {"unattended_result", "unattended_l2"} <= kinds
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        di = c.post("/api/v1/dependencies/PRICING_API/declare", json={"note": "test"}).json()["id"]
        c.post("/api/v1/dependencies/PRICING_API/declare", json={"note": "again"})
        assert len(notes(kind="outage_opened", ref=f"outage:{di}")) == 1
        c.post(f"/api/v1/dependency-incidents/{di}/recover")
    assert len(notes(kind="outage_recovered_l2", ref=f"outage:{di}")) == 1


def test_uat_mails_testers_only_and_unknown_user_is_skipped(services, monkeypatch):
    from genie_ai.notify import outbox

    as_uat(monkeypatch)
    t = outbox.enqueue("t", f"t:{rid()}", ["user:u1"], "s", "<p>x</p>")
    a = outbox.enqueue("t", f"t:{rid()}", ["user:u2"], "s", "<p>x</p>")
    b = outbox.enqueue("t", f"t:{rid()}", ["user:nobody"], "s", "<p>x</p>")
    team = outbox.enqueue("t", f"t:{rid()}", ["prod_support"], "s", "<p>x</p>")
    assert outbox.enqueue("t", "dup-key", ["user:u1"], "s", "x") and outbox.enqueue("t", "dup-key", ["user:u1"], "s", "x") is None
    outbox.dispatch()
    with session_scope() as s:
        nt, na, nb, nteam = (s.get(Notification, x) for x in (t, a, b, team))
        assert nt.status == "sent" and nt.recipients == ["u1@allowed.test"]  # tester listed by employee number
        assert na.status == "preview" and na.recipients == [] and "not a UAT test user" in na.error
        assert nb.status == "skipped" and "no email for user nobody" in nb.error
        assert nteam.status == "sent" and nteam.recipients == ["support@allowed.test"]


def test_tester_listed_by_email_and_dev_prod_rules(services, monkeypatch):
    from genie_ai import pilot
    from genie_ai.notify import outbox

    as_uat(monkeypatch)
    monkeypatch.setenv("GENIE_UAT_TEST_USERS", '["REAL.USER@company.test"]')
    get_settings.cache_clear()
    assert outbox.resolve(["user:u2"])[0] == ["real.user@company.test"]
    monkeypatch.setenv("GENIE_ENV", "dev")
    get_settings.cache_clear()
    to, previews, _ = outbox.resolve(["user:u1", "prod_support"])
    assert to == ["support@allowed.test"] and previews == ["user u1: DEV – user e-mails are never sent"]
    monkeypatch.setenv("GENIE_ENV", "prod")
    get_settings.cache_clear()
    monkeypatch.setattr(pilot, "is_shadow", lambda: False)
    assert outbox.resolve(["user:u2"])[0] == ["real.user@company.test"]  # PROD: the real user, no list
    monkeypatch.setattr(pilot, "is_shadow", lambda: True)
    assert "shadow mode" in outbox.resolve(["user:u2"])[1][0]

    monkeypatch.undo()
    get_settings.cache_clear()

def test_uat_refuses_real_email_without_test_users():
    with pytest.raises(RuntimeError, match="UAT_TEST_USERS"):
        Settings(env="uat", notify_provider="ews", uat_test_users=[], notify_allowlist=[]).safety_check()
    Settings(env="uat", notify_provider="ews", notify_allowlist=["90000001"], auth_mode="login",
             sso_token_url="https://sso.test/t", role_groups={"admin": ["g"]}).safety_check()  # old name still works


def test_integration_api_status_and_tests_hide_secrets(services):
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        st = c.get("/api/v1/integrations/status")
        assert st.status_code == 200 and "jira-pat" not in st.text and "graph-secret" not in st.text
        assert st.json()["email"]["env"] == "dev"
        assert c.post("/api/v1/integrations/jira/test").json() == {"ok": True, "account": "svc-genie",
                                                                   "project": "Genie L2", "issue_types": ["Bug"], "epic": None,
            "fields_check": {"checked": False, "problems": [], "note": "this Jira does not offer createmeta"}}
        e = c.post("/api/v1/integrations/email/test", json={"to": "someone@company.test"}).json()
        assert e["status"] == "sent" and e["recipients"] == ["someone@company.test"]  # a test e-mail goes where typed
        dt = c.post("/api/v1/integrations/directory/test", json={"user_id": "u1"}).json()
        assert dt == {"ok": True, "found": True, "email": "u1@allowed.test", "name": "User One"}
        assert c.post("/api/v1/integrations/directory/test", json={"user_id": "x' or 1 eq 1"}).json()["found"] is False
        assert c.get("/api/v1/notifications?kind=test").json()["total"] >= 1


def test_ticket_preview_stays_masked_and_simulate_requests_it(services):
    from genie_ai.api.main import create_app

    run_id = rid()
    raw = log("[INFO] : Booking ISIN US0378331005 for jane.doe@example.com;",
              "[ERROR] : System.InvalidOperationException: Sequence contains no elements for US0378331005 P;",
              "   at Bot.Alloc.Pick() in C:\\src\\Alloc.cs:line 12;")
    get_store(get_settings()).put(f"incidents/incoming/{run_id}/log.txt", raw)
    process_run(run_id, {"bot": "BOT_PV", "user_id": "u1"}, raw, source_key=f"incidents/incoming/{run_id}/meta.json")
    with session_scope() as s:
        inc_id = s.scalar(select(Incident.id).where(Incident.run_id == run_id))
    with TestClient(create_app()) as c:
        p = c.get(f"/api/v1/incidents/{inc_id}/ticket-preview").json()
        assert p["draft"] is True and p["summary"].startswith("BOT_PV - ")
        assert "h3. Problem statement:" in p["description"] and "h3. L2 Resolution:" in p["description"]
        assert p["labels"] == ["GENIE-AI-Support"] and f"Genie reference: R-{run_id}"[:30] in p["description"]
        body = p["summary"] + p["description"]
        assert "US0378331005" not in body and "jane.doe" not in body and "<ISIN" in body  # preview never unmasks
        assert "Log excerpt" not in body and "AI-RCA" not in body and "Rerun after" not in body  # no logs, no AI
        assert c.post(f"/api/v1/intake/simulate-submission/{inc_id}").status_code == 200
        assert c.get(f"/api/v1/incidents/{inc_id}/ticket-preview").json()["draft"] is False
    with session_scope() as s:  # leave nothing pending for the other tests
        s.scalar(select(TicketRequest).where(TicketRequest.run_id == run_id)).status = "rejected"


def test_tickets_go_under_the_epic(services, monkeypatch):
    from genie_ai.integrations.jira import build_fields

    run_id = rid()
    raw = log("[ERROR] : System.InvalidOperationException: Sequence contains no elements;")
    process_run(run_id, {"bot": "BOT_EP", "user_id": "u1"}, raw)
    with session_scope() as s:
        inc = s.scalar(select(Incident).where(Incident.run_id == run_id))
        tr = TicketRequest(incident_id=inc.id, run_id=run_id, user_id="u1", comments_raw="", comments_masked="")
        monkeypatch.setenv("GENIE_JIRA_EPIC_KEY", "GEN-42")
        monkeypatch.setenv("GENIE_JIRA_EPIC_LINK_FIELD", "customfield_10008")
        get_settings.cache_clear()
        assert build_fields(inc, None, tr, preview=True)["customfield_10008"] == "GEN-42"
        monkeypatch.setenv("GENIE_JIRA_EPIC_LINK_FIELD", "")
        get_settings.cache_clear()
        assert build_fields(inc, None, tr, preview=True)["parent"] == {"key": "GEN-42"}
    monkeypatch.setenv("GENIE_JIRA_EPIC_KEY", "OTHER-1")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="not in project"):
        get_settings().safety_check()


def test_jira_400_shows_jiras_reason_and_field_check(monkeypatch):
    """A rejected create names the field; Test Jira connection finds it before any ticket is attempted."""
    from genie_ai.connectors.jira import JiraClient
    from genie_ai.integrations.jira import check_create_fields

    def fake(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/rest/api/2/issue":
            return httpx.Response(400, json={"errorMessages": [], "errors": {
                "customfield_10008": "Field 'customfield_10008' cannot be set. It is not on the appropriate screen."}})
        if p == "/rest/api/2/issue/createmeta/GEN/issuetypes":
            return httpx.Response(200, json={"values": [{"id": "1", "name": "Bug"}, {"id": "3", "name": "Task"}]})
        if p == "/rest/api/2/issue/createmeta/GEN/issuetypes/1":
            return httpx.Response(200, json={"values": [
                {"fieldId": "summary", "name": "Summary", "required": True},
                {"fieldId": "customfield_10100", "name": "Epic Link", "required": False},
                {"fieldId": "customfield_20000", "name": "Team", "required": True, "hasDefaultValue": False},
                {"fieldId": "priority", "name": "Priority", "required": True, "hasDefaultValue": True}]})
        return httpx.Response(404)

    for k, v in {"JIRA_BASE_URL": "https://jira.test", "JIRA_PROJECT_KEY": "GEN", "JIRA_PAT": "x",
                 "JIRA_EPIC_KEY": "GEN-42", "JIRA_EPIC_LINK_FIELD": "customfield_10008"}.items():
        monkeypatch.setenv(f"GENIE_{k}", v)
    get_settings.cache_clear()
    set_test_transport(httpx.MockTransport(fake))
    try:
        with pytest.raises(IntegrationError, match="customfield_10008: Field 'customfield_10008' cannot be set"):
            JiraClient().create({"summary": "x"})
        chk = check_create_fields(JiraClient())
        text = " ".join(chk["problems"])
        assert "customfield_10008 is not on the 'Bug' create screen" in text and "customfield_10100 (Epic Link)" in text
        assert chk["required_missing"] == ["customfield_20000 (Team)"]  # priority has a default
        monkeypatch.setenv("GENIE_JIRA_EPIC_LINK_FIELD", "customfield_10100")
        monkeypatch.setenv("GENIE_JIRA_EXTRA_FIELDS", '{"customfield_20000": {"value": "Prod Support"}}')
        get_settings.cache_clear()
        assert check_create_fields(JiraClient())["problems"] == []
        monkeypatch.setenv("GENIE_JIRA_ISSUE_TYPE", "Story")
        get_settings.cache_clear()
        with pytest.raises(IntegrationError, match="issue type 'Story' is not available"):
            check_create_fields(JiraClient())
    finally:
        set_test_transport(None)
        get_settings.cache_clear()


def test_known_issue_ticket_mails_the_team_in_dev(services):
    """One Jira ticket for a known issue: the Genie team mailbox is told, even in DEV."""
    from genie_ai import known_issues

    tag = rid()[:6]
    services.next_key = 9000  # keys from earlier tests in the shared database must not collide
    incs = [process_run(rid(), {"bot": "KI_MAIL", "task": "T", "user_id": u}, defect_log(tag)) for u in ("u1", "u2", "u3")]
    known_issues.rebuild("test")
    with session_scope() as s:
        ki_id = s.get(Incident, incs[0].id).known_issue_id
    assert ki_id
    d = known_issues.confirm(ki_id, "l2", raise_jira=True)
    key = d["jira_key"]
    assert key.startswith("GEN-")
    n = [x for x in notes(kind="ticket_l2") if x.ref == key]
    assert len(n) == 1 and n[0].targets == ["prod_support"]
    worker.run_once()
    assert any(f"New Genie ticket {key}" in m["subject"] and
               [r["emailAddress"]["address"] for r in m["toRecipients"]] == ["support@allowed.test"]
               for m in services.mail)


def _inc_id(run_id):
    with session_scope() as s:
        return s.scalar(select(Incident.id).where(Incident.run_id == run_id))


def _status(run_id: str) -> dict:
    return json.loads(get_store(get_settings()).get(f"incidents/status/{run_id}.json"))


def test_ticket_already_raised_is_shown_and_add_me_puts_the_user_into_users_affected(services, monkeypatch):
    """FR-21: A raises a ticket → B's open window says 'Ticket already raised – KEY'; B clicks 'Add me' → B's
    employee number is in Users Affected straight away; C's later run is told about the open ticket at once."""
    as_uat(monkeypatch)
    services.next_key = 21000  # its own ticket numbers: earlier tests leave GEN-1… (some Done) in the shared database
    bot = "BOT_FR21"
    a, b, c = rid(), rid(), rid()
    process_run(a, {"bot": bot, "user_id": "4520101", "task": "Cash Recon"}, defect_log("fr21"))
    process_run(b, {"bot": bot, "user_id": "4520102", "task": "Cash Recon"}, defect_log("fr21"))
    assert not (_status(b).get("ticket") or {}).get("key")
    create_ticket_request(a, source="user", user_id="4520101")
    worker.run_once()
    key = ticket(a).jira_key
    assert key
    sa, sb = _status(a)["ticket"], _status(b)["ticket"]
    assert sa["key"] == key and sa["state"] == "raised" and sa["action"] == "none" and "Ticket raised" in sa["message"]
    assert sb["key"] == key and sb["state"] == "already_raised" and sb["action"] == "add_me"
    assert sb["message"].startswith(f"Ticket already raised – {key}")

    process_run(c, {"bot": bot, "user_id": "4520103", "task": "Cash Recon"}, defect_log("fr21"))
    sc_ = _status(c)["ticket"]
    assert sc_["key"] == key and sc_["action"] == "add_me"

    create_ticket_request(b, source="user", user_id="4520102")  # B: "Add me to KEY"
    worker.run_once()
    assert ticket(b).status == "linked" and ticket(b).jira_key == key
    sb = _status(b)["ticket"]
    assert sb["state"] == "linked" and sb["action"] == "none" and "You have been added" in sb["message"]
    desc = services.issues[key]["description"]
    assert "4520101" in desc and "4520102" in desc
    assert "4520103" not in desc and "without asking to be added: *1 user(s)" in desc  # C: counted, not listed


def _ki_of(run_id: str):
    from genie_ai.db import KnownIssue

    with session_scope() as s:
        inc = s.scalar(select(Incident).where(Incident.run_id == run_id))
        ki = s.get(KnownIssue, inc.known_issue_id) if inc.known_issue_id else None
        if ki is not None:
            s.expunge(ki)
        return ki


def test_known_problem_is_grouped_automatically_and_has_one_ticket_for_everyone(services, monkeypatch):
    """No L2 confirmation: two users with the same defect (different tasks) are one known problem straight away;
    A raises the ticket → B's window says it is being raised, then 'already raised – KEY' with Add me; C who
    hits it later is told at once; Users Affected lists A and B, and counts C."""
    as_uat(monkeypatch)
    services.next_key = 22000
    bot = "BOT_AUTO1"
    a, b, c = rid(), rid(), rid()
    process_run(a, {"bot": bot, "user_id": "4520201", "task": "Task One"}, defect_log("auto1"))
    process_run(b, {"bot": bot, "user_id": "4520202", "task": "Task Two"}, defect_log("auto1"))
    ki = _ki_of(b)
    assert ki is not None and ki.status == "confirmed" and ki.confirmed_by == "auto" and ki.confidence == "high"
    assert _ki_of(a).id == ki.id and not ki.jira_key
    assert _status(a)["known_issue"]["id"] == ki.id  # A's window was told after the fact
    assert "Other users have hit this problem too" in _status(b)["message"]

    create_ticket_request(a, source="user", user_id="4520201")
    sb = _status(b)["ticket"]
    assert sb["state"] == "requested" and "being raised" in sb["message"] and sb["action"] == "none"
    assert _status(a)["ticket"]["state"] == "requested"

    worker.run_once()
    key = _ki_of(a).jira_key
    assert key and ticket(a).jira_key == key and ticket(a).status == "raised"
    assert len([1 for m, p, d in services.calls if p == "/rest/api/2/issue" and m == "POST"]) == 1
    sa, sb = _status(a)["ticket"], _status(b)["ticket"]
    assert sa["state"] == "raised" and sa["key"] == key
    assert sb["state"] == "already_raised" and sb["action"] == "add_me" and sb["message"].startswith(
        f"Ticket already raised – {key}")

    process_run(c, {"bot": bot, "user_id": "4520203", "task": "Task Three"}, defect_log("auto1"))
    sc_ = _status(c)["ticket"]
    assert sc_["key"] == key and sc_["action"] == "add_me" and sc_["message"].startswith("Ticket already raised")

    create_ticket_request(b, source="user", user_id="4520202")  # B: Add me
    assert ticket(b).status == "linked" and ticket(b).jira_key == key
    assert _status(b)["ticket"]["state"] == "linked"
    worker.run_once()
    desc = services.issues[key]["description"]
    assert "4520201" in desc and "4520202" in desc  # A raised it, B clicked Add me
    assert "4520203" not in desc and "without asking to be added: *1 user(s), 1 run(s)*" in desc  # C is counted only
    logs = desc.split("Log File Path(s)")[1].split("L2 RCA")[0]
    assert f"INC-{_inc_id(c)}" not in logs and "1 more failed run(s)" in logs  # C did not click Add me: no log row
    create_ticket_request(c, source="user", user_id="4520203")  # C (another task) clicks Add me
    worker.run_once()
    issue = services.issues[key]
    assert issue["summary"].startswith(f"{bot} - ") and "Task Three" not in issue["summary"]
    assert f"INC-{_inc_id(c)}" in issue["description"].split("Log File Path(s)")[1]
    assert "Tasks affected (3)" in issue["description"]


def test_high_confidence_defect_raises_its_own_ticket_at_three_users(services, monkeypatch):
    as_uat(monkeypatch)
    services.next_key = 23000
    bot = "BOT_AUTO2"
    runs = [rid() for _ in range(3)]
    for n, r in enumerate(runs[:2]):
        process_run(r, {"bot": bot, "user_id": f"452030{n}", "task": "T"}, defect_log("auto2"))
    with session_scope() as s:
        assert not s.scalar(select(TicketRequest).join(Incident, Incident.id == TicketRequest.incident_id)
                            .where(Incident.bot == bot))  # 2 users: not yet
    process_run(runs[2], {"bot": bot, "user_id": "4520302", "task": "T"}, defect_log("auto2"))
    with session_scope() as s:
        tr = s.scalar(select(TicketRequest).join(Incident, Incident.id == TicketRequest.incident_id)
                      .where(Incident.bot == bot))
        assert tr is not None and tr.source == "auto"
    assert _status(runs[0])["ticket"]["state"] == "requested"
    worker.run_once()
    key = _ki_of(runs[0]).jira_key
    assert key and _status(runs[1])["ticket"]["action"] == "add_me"
    desc = services.issues[key]["description"]
    assert not any(u in desc for u in ("4520300", "4520301", "4520302"))  # raised by Genie Pulse: nobody asked yet
    assert "without asking to be added: *3 user(s), 3 run(s)*" in desc


def shared_log(frame: str) -> bytes:
    return log("[INFO] : Logging in to ICON;",
               "[ERROR] : System.InvalidOperationException: ICON session token expired before login completed\n"
               f"   at {frame}() in C:\\src\\Login.cs:line 40\n"
               "   at Bot.Main.Run() in C:\\src\\Main.cs:line 9;")


def test_a_known_issue_is_for_one_bot_but_any_of_its_tasks(services, monkeypatch):
    as_uat(monkeypatch)
    x1, x2, x3, y1 = rid(), rid(), rid(), rid()
    process_run(x1, {"bot": "BOT_X", "user_id": "4520401", "task": "T1"}, shared_log("Genie.Common.IconLogin.Login"))
    process_run(x2, {"bot": "BOT_X", "user_id": "4520402", "task": "T1"}, shared_log("Genie.Common.IconLogin.Login"))
    ki = _ki_of(x2)
    assert ki is not None
    process_run(x3, {"bot": "BOT_X", "user_id": "4520405", "task": "T2"}, shared_log("Genie.Common.IconLogin.Login"))
    assert _ki_of(x3).id == ki.id  # another task of the same bot joins
    # the same error in the same shared code in another bot: its own issue, never merged
    process_run(y1, {"bot": "BOT_Y", "user_id": "4520403", "task": "T1"}, shared_log("Genie.Common.IconLogin.Login"))
    ky = _ki_of(y1)
    assert ky is None or ky.id != ki.id
    with session_scope() as s:
        assert s.get(KnownIssue, ki.id).other_bots in (None, [])


def test_add_me_tells_the_team_once_combined_and_a_fixed_ticket_answers_fix_ready(services, monkeypatch):
    from datetime import timedelta

    from genie_ai.db import KnownIssue, Notification, utcnow
    from genie_ai.notify import events

    as_uat(monkeypatch)
    services.next_key = 24000
    bot = "BOT_ADDME"
    a, b, c, d = rid(), rid(), rid(), rid()
    for r, u in ((a, "4520401"), (b, "4520402"), (c, "4520403")):
        process_run(r, {"bot": bot, "user_id": u, "task": "Cash Recon"}, defect_log("addme"))
    create_ticket_request(a, source="user", user_id="4520401")
    worker.run_once()
    key = ticket(a).jira_key
    create_ticket_request(b, source="user", user_id="4520402")  # Add me
    create_ticket_request(c, source="user", user_id="4520403")  # Add me, a minute later

    def team_mails():
        with session_scope() as s:
            return list(s.scalars(select(Notification).where(Notification.kind == "ticket_users_added",
                                                             Notification.ref == key)))

    events.add_me_digest()
    assert not team_mails()  # waits up to 10 minutes to combine
    events.add_me_digest(utcnow() + timedelta(minutes=11))
    m = team_mails()
    assert len(m) == 1 and "2 user(s) added" in m[0].subject
    assert "4520402" not in m[0].body_html and "4520403" not in m[0].body_html  # counts and incident numbers only
    events.add_me_digest(utcnow() + timedelta(minutes=30))
    assert len(team_mails()) == 1  # never twice

    # gap A: the fix is already in testing – a new Add me is not added; GenieGuard says "a fix is ready"
    with session_scope() as s:
        ki = s.scalar(select(KnownIssue).where(KnownIssue.jira_key == key))
        ki.status = "in_testing"
    process_run(d, {"bot": bot, "user_id": "4520404", "task": "Cash Recon"}, defect_log("addme"))
    create_ticket_request(d, source="user", user_id="4520404")
    tr = ticket(d)
    assert tr.status == "handled" and tr.handled_by == "fix-ready" and tr.jira_key == key
    assert _status(d)["state"] == "FIX_READY"


def test_outage_runs_never_get_a_ticket_each_and_eta_reaches_users(services):
    """Several users hit a declared outage and click Raise ticket: no Jira ticket at all (the team already has one alert),
    the window says why. A new ETA reaches the users who already failed – window and one email each."""
    import json as _json

    from genie_ai.api.main import create_app

    api = log("[INFO] : Calling Pricing API;",
              "[ERROR] : System.Net.WebException: The remote server returned an error: (503) Service Unavailable. "
              "Pricing API did not respond.;")
    with TestClient(create_app()) as c:
        di = c.post("/api/v1/dependencies/PRICING_API/declare", json={"note": "down"}).json()["id"]
        runs = []
        for u, t in (("u1", "Prices"), ("u2", "Curves"), ("u1", "Curves")):
            r = rid()
            process_run(r, {"bot": "BOT_OUT", "task": t, "user_id": u}, api, origin="guard")
            create_ticket_request(r, source="user", user_id=u)
            runs.append(r)
        for r in runs:
            tr = ticket(r)
            assert tr.status == "handled" and tr.handled_by == "outage" and not tr.jira_key
        from genie_ai.integrations import jira as jira_mod

        assert jira_mod.process_pending()["raised"] == 0
        store = get_store(get_settings())
        doc = _json.loads(store.get(f"incidents/status/{runs[0]}.json"))
        assert doc["ticket"]["state"] == "outage" and "No ticket needed" in doc["ticket"]["message"]

        r2 = c.post("/api/v1/dependencies/PRICING_API/declare", json={"eta": "15:30"}).json()
        assert r2["updated_users"] is True
        doc = _json.loads(store.get(f"incidents/status/{runs[1]}.json"))
        assert "Expected back: 15:30." in doc["message"] and doc["outage"]["eta"] == "15:30"
        mails = notes(kind="outage_updated", ref=f"outage:{di}")
        assert len(mails) == 2  # one per user and bot (u1 failed twice: still one email)
        c.post("/api/v1/dependencies/PRICING_API/declare", json={"eta": "15:30"})  # same ETA again: no new email
        assert len(notes(kind="outage_updated", ref=f"outage:{di}")) == 2


def test_correlation_shows_the_same_error_across_bots_and_l2_decides(services, monkeypatch):
    as_uat(monkeypatch)
    from genie_ai import correlation

    runs = [("BOT_C1", "4520501", "T1"), ("BOT_C1", "4520502", "T1"), ("BOT_C1", "4520503", "T2"),
            ("BOT_C2", "4520504", "T1"), ("BOT_C2", "4520505", "T1")]
    ids = []
    for bot, user, task in runs:
        r = rid()
        ids.append(r)
        process_run(r, {"bot": bot, "user_id": user, "task": task}, shared_log("Genie.Common.IconLogin.Login"))
    k1, k2 = _ki_of(ids[0]), _ki_of(ids[3])
    assert k1 and k2 and k1.id != k2.id and k1.bot == "BOT_C1" and k2.bot == "BOT_C2"
    c = correlation.build(days=7)
    err = next(e for e in c["errors"] if {b["bot"] for b in e["bots"]} >= {"BOT_C1", "BOT_C2"})
    mine = {b["bot"]: b["tasks"] for b in err["bots"] if b["bot"] in ("BOT_C1", "BOT_C2")}
    assert mine == {"BOT_C1": ["T1", "T2"], "BOT_C2": ["T1"]} and err["users"] >= 5
    assert any(s["frame"] == "Genie.Common.IconLogin.Login" and {"BOT_C1", "BOT_C2"} <= set(s["bots"])
               for s in c["shared_code"])
    sug = next(s for s in correlation.build(days=7, bot="BOT_C1")["suggestions"]
               if {s["a"]["id"], s["b"]["id"]} == {k1.id, k2.id})
    assert sug["strength"] == "high" and sug["decision"] == ""
    assert {(h["bot"], h["task"]) for h in c["heat"]} >= {("BOT_C1", "T1"), ("BOT_C1", "T2"), ("BOT_C2", "T1")}
    from genie_ai.api.main import create_app

    monkeypatch.setenv("GENIE_AUTH_ALLOWED_USERS", '["l2.reviewer"]')
    get_settings.cache_clear()
    h = {"X-Genie-User": "l2.reviewer", "X-Requested-With": "genie"}
    with TestClient(create_app()) as cl:
        r = cl.post("/api/v1/correlation/links", headers=h,
                    json={"a": k1.id, "b": k2.id, "state": "related", "note": "same login library"})
        assert r.status_code == 200, r.text
        assert cl.get("/api/v1/correlation?days=7", headers=h).status_code == 200
        assert cl.get(f"/api/v1/known-issues/{k1.id}/related", headers=h).json()[0]["id"] == k2.id
    assert correlation.related_for(k1.id)[0]["id"] == k2.id
    assert next(s for s in correlation.build(days=7, bot="BOT_C2")["suggestions"]
                if {s["a"]["id"], s["b"]["id"]} == {k1.id, k2.id})["decision"] == "related"
    assert "4520501" not in json.dumps(c)  # counts only, never user IDs
