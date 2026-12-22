"""PSID mode login_user: nothing outside is called before the first console sign-in."""

from genie_ai import health, secrets
from genie_ai.config import Settings, get_settings


def test_no_outside_checks_before_the_first_sign_in(monkeypatch):
    base = get_settings()
    st = Settings(genie_auth_psid_mode="login_user", genie_auth_url="https://auth.example", passkeys={"jira_token": "PK1"},
                  data_dir=base.data_dir, database_url=base.database_url)
    monkeypatch.setattr("genie_ai.config.get_settings", lambda: st)
    secrets.reset()
    assert secrets.waiting_for_sign_in(st)
    called = []
    monkeypatch.setitem(health.CHECKS, "jira", lambda: called.append("jira") or ("ok", "", 1))
    out = health.run_checks(force=True)
    assert out["jira"] == "unknown" and called == []
    secrets._login_psid = "90000001"
    assert not secrets.waiting_for_sign_in(st)
    secrets.reset()
