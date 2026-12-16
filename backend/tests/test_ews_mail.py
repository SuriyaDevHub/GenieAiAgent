"""Email from the shared Outlook mailbox over EWS (GENIE_NOTIFY_PROVIDER=ews)."""

import pytest

from genie_ai.config import Settings, get_settings
from genie_ai.contracts import IntegrationError
from genie_ai.db import Notification, session_scope


@pytest.fixture
def ews(monkeypatch):
    env = {"NOTIFY_PROVIDER": "ews", "EWS_MAILBOX": "genie.shared@allowed.test", "EWS_DOMAIN": "CORP",
           "EWS_USERNAME": "svc_genie", "EWS_PASSWORD": "s3cret-pass", "EWS_ENDPOINT": "https://mail.test/EWS/Exchange.asmx",
           "UAT_TEST_USERS": '["u1"]',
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
    assert to == ["genie.team@allowed.test", "l2@allowed.test"] and subject.startswith("[TEST] [DEV]")
    # DEV: the configured team To/Cc are always delivered, even when not on the allow-list
    assert cc == ["lead@allowed.test", "boss@other.test"]
    with session_scope() as s:
        n = s.get(Notification, nid)
        assert n.status == "sent" and "cc:lead@allowed.test" in n.recipients


def test_team_cc_is_never_filtered(ews, monkeypatch):
    from genie_ai.notify import outbox

    monkeypatch.setenv("GENIE_ENV", "uat")
    get_settings.cache_clear()
    outbox.enqueue("t", "ews:team-uat", ["prod_support"], "New ticket", "<p>x</p>")
    outbox.dispatch()
    assert ews[-1][2] == ["lead@allowed.test", "boss@other.test"]  # configured team addresses always get it
    monkeypatch.undo()
    get_settings.cache_clear()


def test_dev_never_emails_users_but_still_mails_the_team(ews, monkeypatch):
    from genie_ai import pilot
    from genie_ai.notify import directory, outbox

    monkeypatch.setattr(pilot, "is_shadow", lambda: False)
    monkeypatch.setattr(pilot, "get", lambda k, *a: True)
    monkeypatch.setattr(directory, "lookup", lambda uid: ("user@allowed.test", "User"))
    nid = outbox.enqueue("t", "ews:dev-user", ["user:90000001"], "Fixed", "<p>x</p>")
    outbox.dispatch()
    with session_scope() as s:
        n = s.get(Notification, nid)
        assert n.status == "preview" and n.recipients == [] and "DEV – user e-mails are never sent" in n.error
    outbox.enqueue("t", "ews:dev-team", ["prod_support", "user:90000001"], "Raised", "<p>x</p>")
    outbox.dispatch()
    assert ews[-1][0] == ["genie.team@allowed.test", "l2@allowed.test"]


def test_user_mail_has_no_cc(ews, monkeypatch):
    from genie_ai.notify import outbox

    monkeypatch.setenv("GENIE_ENV", "uat")
    monkeypatch.setenv("GENIE_UAT_TEST_USERS", '["someone@allowed.test"]')
    get_settings.cache_clear()
    outbox.enqueue("t", "ews:user", ["someone@allowed.test"], "Fixed", "<p>x</p>")
    outbox.dispatch()
    assert ews[-1][0] == ["someone@allowed.test"] and ews[-1][2] == []

    monkeypatch.undo()
    get_settings.cache_clear()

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


def test_uat_ews_needs_test_users():
    with pytest.raises(RuntimeError, match="UAT_TEST_USERS"):
        Settings(env="uat", notify_provider="ews", uat_test_users=[], notify_allowlist=[]).safety_check()


def test_user_lookup_via_exchange(ews, monkeypatch):
    from types import SimpleNamespace

    from genie_ai.connectors import ews_mail
    from genie_ai.notify import directory

    calls = []

    def resolve(names, **kw):
        calls.append(names[0])
        if names[0] == "90000001":  # bare login matches one mailbox
            return [(SimpleNamespace(email_address="first.last@allowed.test", mailbox_type="Mailbox", name="Last, First"),
                     SimpleNamespace(display_name="First Last"))]
        if names[0].endswith("90000002"):  # ambiguous → nobody (never mail the wrong person)
            m = SimpleNamespace(email_address="x@allowed.test", mailbox_type="Mailbox", name="x")
            return [(m, None), (m, None)]
        return [RuntimeError("no results")]

    monkeypatch.setattr(ews_mail, "_account", lambda: SimpleNamespace(protocol=SimpleNamespace(resolve_names=resolve)))
    monkeypatch.setenv("GENIE_DIRECTORY_PROVIDER", "ews")
    monkeypatch.setenv("GENIE_DIRECTORY_CACHE_HOURS", "0")
    get_settings.cache_clear()
    assert directory.lookup("90000001", refresh=True) == ("first.last@allowed.test", "First Last")
    assert calls[:2] == ["CORP\\90000001", "90000001"]
    assert directory.lookup("90000002", refresh=True) is None
    assert directory.lookup("90000009", refresh=True) is None


def test_dev_starts_without_allowlist(monkeypatch):
    monkeypatch.setenv("GENIE_NOTIFY_ALLOWLIST", "[]")
    Settings(env="dev", notify_provider="ews").safety_check()
