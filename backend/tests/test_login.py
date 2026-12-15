"""Console login (GENIE_AUTH_MODE=login): SSO password grant -> AD groups -> role -> session cookie."""

import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from genie_ai import auth
from genie_ai.config import get_settings
from genie_ai.connectors.http import set_test_transport
from genie_ai.db import AuditLog, UserSession, session_scope

PASSWORD = "S3cret-Pass!"
USERS = {  # username -> authorities (AD groups)
    "mgr1": ["GG-GENIE-MANAGER", "Domain Users"],
    "l2one": ["gg-genie-l2"],
    "view1": ["GG-GENIE-VIEW"],
    "nobody": ["Domain Users"],
}


def _jwt(claims: dict) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


def sso_server(request: httpx.Request) -> httpx.Response:
    form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
    user = form.get("username")
    if form.get("grant_type") != "password" or user not in USERS or form.get("password") != "S3cret-Pass%21":
        return httpx.Response(401, json={"error": "invalid_grant", "error_description": "Bad credentials " + PASSWORD})
    return httpx.Response(200, json={"access_token": _jwt({"user_name": user, "name": f"User {user}",
                                                           "authorities": USERS[user]})})


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("GENIE_AUTH_MODE", "login")
    monkeypatch.setenv("GENIE_SSO_TOKEN_URL", "https://sso.test/oauth/token")
    monkeypatch.setenv("GENIE_ROLE_GROUPS", json.dumps({"manager": ["GG-Genie-Manager"], "admin": ["GG-Genie-L2"],
                                                        "viewer": ["GG-Genie-View"]}))
    get_settings.cache_clear()
    set_test_transport(httpx.MockTransport(sso_server))
    auth._failures.clear()
    with session_scope() as s:  # each test starts with nobody signed in
        s.query(UserSession).delete()
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        c.headers["X-Requested-With"] = "genie"
        yield c
    set_test_transport(None)
    for k in ("GENIE_AUTH_MODE", "GENIE_SSO_TOKEN_URL", "GENIE_ROLE_GROUPS"):
        monkeypatch.delenv(k)
    get_settings.cache_clear()


def login(c, user, password=PASSWORD):
    return c.post("/api/v1/auth/login", json={"username": user, "password": password})


def test_login_page_info_is_public_and_console_needs_session(client):
    c = client
    assert c.get("/api/v1/auth/info").json()["auth_mode"] == "login"
    assert c.get("/api/v1/incidents").status_code == 401
    assert c.get("/api/v1/incidents", headers={"X-Dev-User": "mgr1", "X-Genie-User": "mgr1"}).status_code == 401


def test_roles_from_ad_groups_and_permissions(client):
    c = client
    r = login(c, "view1")
    assert r.status_code == 200 and r.json()["role"] == "viewer"
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=strict" in r.headers["set-cookie"].lower()
    assert PASSWORD not in r.text and "access_token" not in r.text  # no password, no JWT to the browser
    assert c.get("/api/v1/auth/me").json()["display_name"] == "User view1"
    assert c.get("/api/v1/incidents").status_code == 200
    assert c.get("/api/v1/dashboard").status_code == 200
    assert c.get("/api/v1/review/queue").status_code == 403
    assert c.post("/api/v1/kb/search", json={"text": "x"}).status_code == 403

    c.post("/api/v1/auth/logout")
    assert c.get("/api/v1/incidents").status_code == 401
    assert login(c, "l2one").json()["role"] == "admin"  # group match ignores case
    assert c.get("/api/v1/review/queue").status_code == 200
    assert c.post("/api/v1/lab/analyse", json={"text": "x"}).status_code == 200
    assert c.get("/api/v1/kb/index/versions").status_code == 403  # embeddings: manager only
    assert c.get("/api/v1/pilot/controls").status_code == 403  # pilot control: manager only

    c.post("/api/v1/auth/logout")
    assert login(c, "mgr1").json()["role"] == "manager"
    assert c.get("/api/v1/kb/index/versions").status_code == 200
    assert c.get("/api/v1/pilot/controls").status_code == 200


def test_csrf_header_required_for_changes(client):
    c = client
    login(c, "mgr1")
    r = c.post("/api/v1/lab/analyse", json={"text": "x"}, headers={"X-Requested-With": ""})
    assert r.status_code == 403


def test_wrong_password_no_group_and_lockout(client):
    c = client
    r = login(c, "l2one", "wrong")
    assert r.status_code == 401 and PASSWORD not in r.text and "Bad credentials" not in r.text
    assert login(c, "nobody").status_code == 403
    for _ in range(4):
        login(c, "l2one", "wrong")
    assert login(c, "l2one").status_code == 429  # locked even with the right password
    with session_scope() as s:
        actions = [a.action for a in s.query(AuditLog).filter(AuditLog.entity == "user")]
        details = json.dumps([a.details for a in s.query(AuditLog).filter(AuditLog.entity == "user")])
    assert "auth.denied" in actions and PASSWORD not in details


def test_idle_session_expires(client, monkeypatch):
    c = client
    login(c, "view1")
    assert c.get("/api/v1/incidents").status_code == 200
    monkeypatch.setattr(get_settings(), "session_idle_minutes", -1)
    assert c.get("/api/v1/incidents").status_code == 401


def test_login_mode_needs_url_and_groups():
    from genie_ai.config import Settings

    with pytest.raises(RuntimeError, match="SSO_TOKEN_URL"):
        Settings(auth_mode="login").safety_check()
    with pytest.raises(RuntimeError, match="ROLE_GROUPS"):
        Settings(auth_mode="login", sso_token_url="https://x").safety_check()


def test_every_route_has_a_deliberate_permission():
    """Unlisted endpoints default to manager; check the read-only pages a viewer needs stay open."""
    for path in ["/incidents", "/incidents/5", "/dashboard", "/dependencies", "/meta", "/jobs/3"]:
        assert auth.required_role("GET", path) == "viewer", path
    for m, path in [("POST", "/kb/index/build"), ("PUT", "/pilot/controls/ai_enabled"), ("POST", "/triage/reload"),
                    ("GET", "/reports/incidents.csv"), ("POST", "/something/new")]:
        assert auth.required_role(m, path) == "manager", path
    # known issues: everyone can look, L2 (admin) confirms, links, merges and moves incidents
    for path in ["/known-issues", "/known-issues/3"]:
        assert auth.required_role("GET", path) == "viewer", path
    for path in ["/known-issues/rebuild", "/known-issues/3/confirm", "/known-issues/3/update", "/known-issues/3/status",
                 "/known-issues/3/merge", "/incidents/7/known-issue"]:
        assert auth.required_role("POST", path) == "admin", path


def test_users_page_shows_sessions_and_manager_can_end_one(client):
    from fastapi.testclient import TestClient

    from genie_ai.api.main import create_app

    c = client
    with TestClient(create_app()) as other:  # a second browser: the L2 user
        other.headers["X-Requested-With"] = "genie"
        assert login(other, "l2one").status_code == 200
        assert other.get("/api/v1/users/sessions").status_code == 403  # admin cannot see the users page
        login(c, "mgr1")
        page = c.get("/api/v1/users/sessions").json()
        by_user = {a["user_id"]: a for a in page["active"]}
        assert set(by_user) == {"l2one", "mgr1"} and page["by_role"] == {"viewer": 0, "admin": 1, "manager": 1}
        assert by_user["mgr1"]["this_session"] and not by_user["l2one"]["this_session"]
        assert "token_hash" not in str(page)
        assert c.post(f"/api/v1/users/sessions/{by_user['mgr1']['id']}/end").status_code == 400  # own: use Log out
        assert c.post(f"/api/v1/users/sessions/{by_user['l2one']['id']}/end").status_code == 200
        assert other.get("/api/v1/incidents").status_code == 401  # signed out straight away
        events = [e["event"] for e in c.get("/api/v1/users/sessions").json()["events"]]
        assert "signed out by a manager" in events and "signed in" in events


def test_user_ids_shown_to_l2_and_managers_only(client):
    from genie_ai.db import Incident, Run, session_scope

    with session_scope() as s:
        s.add(Run(run_id="r-uid-1", bot="IM", user_id="90000042"))
        s.flush()
        s.add(Incident(run_id="r-uid-1", bot="IM", category="bot_defect", source="ai", decision={"title": "x"}))
    c = client
    login(c, "view1")
    items = c.get("/api/v1/incidents").json()["items"]
    assert items and all(i["user_id"] in ("hidden", "") for i in items)
    assert c.get("/api/v1/incidents", params={"q": "90000042"}).json()["total"] == 0  # viewers cannot search by user
    c.post("/api/v1/auth/logout")
    login(c, "l2one")
    found = c.get("/api/v1/incidents", params={"q": "90000042"}).json()["items"]
    assert [i["user_id"] for i in found] == ["90000042"]
    assert c.get(f"/api/v1/incidents/{found[0]['id']}").json()["user_id"] == "90000042"


def test_client_credentials_are_sent_and_mail_claim_is_kept(monkeypatch):
    """genie-client / genie-secret go with the user's password; the token's "mail" becomes the user's e-mail."""
    from genie_ai.connectors import sso
    from genie_ai.notify import directory

    seen: dict = {}

    def server(request: httpx.Request) -> httpx.Response:
        seen["form"] = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        seen["auth"] = request.headers.get("Authorization", "")
        return httpx.Response(200, json={"access_token": _jwt({"user_name": "90000077", "name": "Test User",
                                                               "authorities": ["GG-GENIE-VIEW"],
                                                               "mail": "test.user@example.com"})})

    monkeypatch.setenv("GENIE_SSO_TOKEN_URL", "https://sso.test/oauth/token")
    monkeypatch.setenv("GENIE_SSO_CLIENT_ID", "genie-client")
    monkeypatch.setenv("GENIE_SSO_CLIENT_SECRET", "genie-secret")
    get_settings.cache_clear()
    set_test_transport(httpx.MockTransport(server))
    try:
        u = sso.authenticate("90000077", PASSWORD)
        assert u.email == "test.user@example.com" and u.authorities == ["GG-GENIE-VIEW"]
        assert seen["form"]["client_id"] == "genie-client" and seen["form"]["client_secret"] == "genie-secret"
        monkeypatch.setenv("GENIE_SSO_CLIENT_AUTH", "basic")
        get_settings.cache_clear()
        sso.authenticate("90000077", PASSWORD)
        assert "client_id" not in seen["form"]
        assert base64.b64decode(seen["auth"].split()[1]).decode() == "genie-client:genie-secret"
        from genie_ai.api.routers.auth import _remember_email

        _remember_email(u)
        assert directory.lookup("90000077") == ("test.user@example.com", "Test User")
    finally:
        set_test_transport(None)
        for k in ("GENIE_SSO_TOKEN_URL", "GENIE_SSO_CLIENT_ID", "GENIE_SSO_CLIENT_SECRET", "GENIE_SSO_CLIENT_AUTH"):
            monkeypatch.delenv(k, raising=False)
        get_settings.cache_clear()
