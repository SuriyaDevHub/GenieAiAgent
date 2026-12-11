"""Console sign-in: the dev stub is refused outside dev, and trusted_header mode needs the IIS header."""

import pytest
from fastapi.testclient import TestClient

from genie_ai.config import Settings, get_settings


@pytest.fixture
def trusted(monkeypatch):
    monkeypatch.setenv("GENIE_AUTH_MODE", "trusted_header")
    monkeypatch.setenv("GENIE_AUTH_ALLOWED_USERS", '["l2.reviewer"]')
    get_settings.cache_clear()
    from genie_ai.api.main import create_app

    with TestClient(create_app()) as c:
        yield c
    monkeypatch.delenv("GENIE_AUTH_MODE")
    monkeypatch.delenv("GENIE_AUTH_ALLOWED_USERS")
    get_settings.cache_clear()


def test_dev_stub_refused_outside_dev():
    with pytest.raises(RuntimeError, match="AUTH_MODE"):
        Settings(env="uat", database_url="sqlite:///uat.db", auth_mode="dev").safety_check()
    Settings(env="uat", database_url="sqlite:///uat.db", auth_mode="trusted_header").safety_check()


def test_trusted_header(trusted):
    assert trusted.get("/api/v1/health/live").status_code == 200  # probes need no sign-in
    assert trusted.get("/api/v1/meta").status_code == 401
    assert trusted.get("/api/v1/meta", headers={"X-Dev-User": "l2.reviewer"}).status_code == 401  # dev header ignored
    assert trusted.get("/api/v1/meta", headers={"X-Genie-User": "CORP\\someone.else"}).status_code == 403
    assert trusted.get("/api/v1/meta", headers={"X-Genie-User": "bad user<script>"}).status_code == 401
    r = trusted.get("/api/v1/meta", headers={"X-Genie-User": "CORP\\L2.Reviewer"})
    assert r.status_code == 200
    r = trusted.get("/api/v1/audit", headers={"X-Genie-User": "l2.reviewer@corp.example"})
    assert r.status_code == 200
