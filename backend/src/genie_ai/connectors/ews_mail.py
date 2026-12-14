"""Email over Exchange Web Services from the shared Outlook mailbox (GENIE_NOTIFY_PROVIDER=ews).

Same approach as the Genie bots' SendMail (EWS + DOMAIN\\username + password + the shared mailbox); the username and
password normally come from Genie Auth passkeys. TLS is always verified (GENIE_CA_BUNDLE for an internal CA).
"""

from __future__ import annotations

import threading

from genie_ai.config import get_settings
from genie_ai.contracts import IntegrationError

_lock = threading.Lock()
_cache: dict = {}


def _user() -> str:
    s = get_settings()
    if not s.ews_username or s.ews_password is None:
        raise IntegrationError("EWS username/password are not set (GENIE_PASSKEYS: ews_username, ews_password)")
    return f"{s.ews_domain}\\{s.ews_username}" if s.ews_domain and "\\" not in s.ews_username else s.ews_username


def _account():
    """One exchangelib Account per (user, mailbox, endpoint) – rebuilt when a passkey changes."""
    import requests
    from exchangelib import DELEGATE, NTLM, Account, Configuration, Credentials
    from exchangelib.protocol import BaseProtocol

    s = get_settings()
    if not s.ews_mailbox:
        raise IntegrationError("GENIE_EWS_MAILBOX (shared mailbox address) is not set")
    user = _user()
    pwd = s.ews_password.get_secret_value()
    key = (user, hash(pwd), s.ews_mailbox, s.ews_endpoint)
    with _lock:
        if _cache.get("key") == key:
            return _cache["account"]
        verify = s.ca_bundle or True  # never False

        class _Verified(requests.adapters.HTTPAdapter):
            def send(self, *a, **kw):
                kw["verify"] = verify
                return super().send(*a, **kw)

        BaseProtocol.HTTP_ADAPTER_CLS = _Verified
        BaseProtocol.TIMEOUT = s.ews_timeout_s
        creds = Credentials(user, pwd)
        try:
            if s.ews_endpoint:
                cfg = Configuration(service_endpoint=s.ews_endpoint, credentials=creds, auth_type=NTLM)
                acc = Account(primary_smtp_address=s.ews_mailbox, config=cfg, autodiscover=False, access_type=DELEGATE)
            else:
                acc = Account(primary_smtp_address=s.ews_mailbox, credentials=creds, autodiscover=True,
                              access_type=DELEGATE)
        except Exception as e:  # noqa: BLE001 – never echo the password; name the failure only
            raise IntegrationError(f"EWS sign-in failed ({type(e).__name__})") from None
        _cache.update(key=key, account=acc)
        return acc


def reset() -> None:
    with _lock:
        _cache.clear()


def check_signin() -> None:
    """Sign in and resolve the shared mailbox (readiness check). Raises IntegrationError on failure."""
    reset()
    acc = _account()
    try:
        acc.protocol.resolve_names([get_settings().ews_mailbox])
    except Exception as e:  # noqa: BLE001
        raise IntegrationError(f"EWS check failed ({type(e).__name__})") from None


def send_mail(to: list[str], subject: str, html: str, cc: list[str] | None = None) -> None:
    from exchangelib import HTMLBody, Mailbox, Message

    acc = _account()
    try:
        Message(account=acc, subject=subject, body=HTMLBody(html),
                to_recipients=[Mailbox(email_address=a) for a in to],
                cc_recipients=[Mailbox(email_address=a) for a in (cc or [])]).send()
    except Exception as e:  # noqa: BLE001
        reset()  # a stale session or changed password: sign in again next time
        raise IntegrationError(f"EWS send failed ({type(e).__name__}: {str(e)[:200]})") from None


def find_user(user_id: str) -> tuple[str, str] | None:
    """Employee number (AD login) → (email, display name) via EWS ResolveNames, searching the company directory.

    Tries DOMAIN\\login first, then the bare login. Only an exact, single mailbox counts – several matches or a
    distribution list give None, so a mail never goes to the wrong person."""
    s = get_settings()
    acc = _account()
    names = ([f"{s.ews_domain}\\{user_id}"] if s.ews_domain else []) + [user_id]
    for name in names:
        try:
            found = acc.protocol.resolve_names([name], return_full_contact_data=True, search_scope="ActiveDirectory")
        except Exception as e:  # noqa: BLE001
            raise IntegrationError(f"EWS user lookup failed ({type(e).__name__})") from None
        hits = [r for r in found if isinstance(r, tuple)]  # errors (e.g. no results) come back as exceptions
        if len(hits) > 1:
            return None
        if hits:
            mailbox, contact = hits[0]
            if getattr(mailbox, "mailbox_type", "Mailbox") not in ("Mailbox", None) or not mailbox.email_address:
                return None
            name_shown = getattr(contact, "display_name", None) or getattr(mailbox, "name", "") or ""
            return mailbox.email_address, name_shown
    return None
