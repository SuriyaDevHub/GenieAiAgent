"""Email from the shared Outlook mailbox over EWS (GENIE_NOTIFY_PROVIDER=ews)."""

import pytest

from genie_ai.config import Settings, get_settings
from genie_ai.contracts import IntegrationError
from genie_ai.db import Notification, session_scope


@pytest.fixture
def ews(monkeypatch):
    env = {"NOTIFY_PROVIDER": "ews", "EWS_MAILBOX": "genie.shared@allowed.test", "EWS_DOMAIN": "CORP",
           "EWS_USERNAME": "svc_genie", "EWS_PASSWORD": "s3cret-pass", "EWS_ENDPOINT": "https://mail.test/EWS/Exchange.asmx",
           "NOTIFY_ALLOWLIST": '["@allowed.test"]', "NOTIFY_REDIRECT_TO": "",
           "PROD_SUPPORT_EMAIL": "genie.team@allowed.test; l2@allowed.test",
           "PROD_SUPPORT_CC": '["lead@allowed.test", "boss@other.test"]'}
    for k, v in env.items():
        monkeypatch.setenv(f"GENIE_{k}", v)
    get_settings.cache_clear()
    sent = []
    from genie_ai.connectors import ews_mail

    monkeypatch.setattr(ews_mail, "send_mail", lambda to, subject, html, cc=None: sent.append((to, subject, cc)))
    yield sent
    monkeypatch.undo()
    get_settings.cache_clear()


def test_team_mail_goes_to_and_cc_from_the_shared_mailbox(ews):
    from genie_ai.notify import outbox

    nid = outbox.enqueue("t", "ews:team", ["prod_support"], "New ticket", "<p>x</p>")
    outbox.dispatch()
    to, subject, cc = ews[-1]
    assert to == ["genie.team@allowed.test", "l2@allowed.test"] and subject.startswith("[DEV]")
    assert cc == ["lead@allowed.test"]  # the allow-list applies to Cc outside PROD as well
    with session_scope() as s:
        n = s.get(Notification, nid)
        assert n.status == "sent" and "cc:lead@allowed.test" in n.recipients


def test_user_mail_has_no_cc(ews):
    from genie_ai.notify import outbox

    outbox.enqueue("t", "ews:user", ["someone@allowed.test"], "Fixed", "<p>x</p>")
    outbox.dispatch()
    assert ews[-1][0] == ["someone@allowed.test"] and ews[-1][2] == []


def test_credentials_and_errors(ews, monkeypatch):
    import exchangelib

    from genie_ai.connectors import ews_mail

    assert ews_mail._user() == "CORP\\svc_genie"

    def boom(*a, **k):
        raise RuntimeError("401 for CORP\\svc_genie with s3cret-pass")

    monkeypatch.setattr(exchangelib, "Account", boom)
    ews_mail.reset()
    with pytest.raises(IntegrationError) as e:
        ews_mail._account()
    assert "s3cret-pass" not in str(e.value) and "RuntimeError" in str(e.value)
    from exchangelib.protocol import BaseProtocol

    assert BaseProtocol.HTTP_ADAPTER_CLS.__name__ == "_Verified"  # TLS verification is forced on


def test_uat_ews_needs_allowlist():
    with pytest.raises(RuntimeError, match="ALLOWLIST"):
        Settings(env="uat", notify_provider="ews", notify_allowlist=[]).safety_check()
