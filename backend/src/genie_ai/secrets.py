"""Fill secret settings from Genie Auth passkeys (GENIE_PASSKEYS / GENIE_OPENAM_PASSKEY).

Called from config.get_settings() when the settings load, again when a user signs in (PSID mode login_user), and
on every intake poll so values past their cache time are fetched again. Connectors are not changed: they keep reading
settings.openam_password, settings.ai_api_key, … exactly as before. Values are never logged or returned by the API.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime

from pydantic import SecretStr

log = logging.getLogger(__name__)

RETRY_AFTER_FAILURE_S = 60  # do not hammer Genie Auth from every get_settings() caller after a failure

_lock = threading.Lock()
_login_psid: str | None = None
_status: dict[str, dict] = {}  # setting → {passkey, state, fetched_at, error}


def current_psid(s) -> str:
    if s.genie_auth_psid_mode == "login_user":
        return _login_psid or s.genie_auth_psid
    return s.genie_auth_psid


def apply(s, *, force: bool = False) -> None:
    """Fetch every mapped passkey for the current PSID and set the matching setting. Never raises."""
    from genie_ai.config import SECRET_FIELDS
    from genie_ai.connectors.genie_auth import get_genie_auth_client

    mapping = s.passkey_map()
    if not mapping or not s.genie_auth_url:
        return
    psid = current_psid(s)
    if not psid:
        with _lock:
            for field, pk in mapping.items():
                _status[field] = {"passkey": pk, "state": "waiting", "fetched_at": None,
                                  "error": "waiting for the first console sign-in (PSID = signed-in user)"}
        return
    client = get_genie_auth_client(s, psid)
    changed = False
    for field, pk in mapping.items():
        with _lock:
            st = _status.get(field) or {}
            if (not force and st.get("state") == "error" and st.get("psid") == psid
                    and time.time() - st.get("failed_at", 0) < RETRY_AFTER_FAILURE_S):
                continue
        try:
            value = client.get_pass_value(pk)  # cached inside the client until passvalue_ttl
            old = getattr(s, field)
            if field in SECRET_FIELDS:
                if old is None or old.get_secret_value() != value:
                    setattr(s, field, SecretStr(value))
                    changed = True
            elif old != value:  # plain setting, e.g. the bucket name
                setattr(s, field, value)
                changed = True
            new = {"passkey": pk, "state": "ok", "psid": psid, "error": "",
                   "fetched_at": st.get("fetched_at") if st.get("state") == "ok" and st.get("psid") == psid
                   else datetime.now(UTC).isoformat(timespec="seconds")}
        except Exception as e:  # noqa: BLE001 – a missing secret must not stop the settings loading
            log.warning("Genie Auth: passkey %s for setting %s failed: %s", pk, field, e)
            new = {"passkey": pk, "state": "error", "psid": psid, "fetched_at": None,
                   "error": str(e)[:300], "failed_at": time.time()}
        with _lock:
            _status[field] = new
    if changed and any(f.startswith("s3_") for f in mapping):
        from genie_ai.connectors import storage

        storage.reset_store()  # S3 clients are built with the keys: rebuild with the new ones


def set_login_psid(user_id: str) -> None:
    """A user signed in: in login_user mode their PSID is used for the secrets from now on."""
    global _login_psid
    from genie_ai.config import get_settings

    s = get_settings()
    if s.genie_auth_psid_mode != "login_user" or not s.passkey_map() or not user_id or user_id == _login_psid:
        return
    _login_psid = user_id
    apply(s, force=True)


def sso_client_credentials(username: str) -> tuple[str, str]:
    """Client id + secret for the sign-in request. In PSID mode login_user nobody has signed in yet on a fresh start,
    so a value still missing is fetched once with the PSID of the person signing in (used for this request only)."""
    from genie_ai.config import get_settings
    from genie_ai.connectors.genie_auth import get_genie_auth_client

    s = get_settings()
    cid = s.sso_client_id or ""
    sec = s.sso_client_secret.get_secret_value() if s.sso_client_secret else ""
    mapping = s.passkey_map()
    missing = [f for f, v in (("sso_client_id", cid), ("sso_client_secret", sec)) if not v and f in mapping]
    if missing and s.genie_auth_url and s.genie_auth_psid_mode == "login_user" and username:
        client = get_genie_auth_client(s, username)
        for f in missing:
            try:
                v = client.get_pass_value(mapping[f])
            except Exception as e:  # noqa: BLE001 – the sign-in then fails with the token service's own answer
                log.warning("Genie Auth: passkey for %s failed at sign-in: %s", f, type(e).__name__)
                continue
            if f == "sso_client_id":
                cid = v
            else:
                sec = v
    return cid, sec


def waiting_for_sign_in(s=None) -> bool:
    """PSID mode login_user: until someone signs in to the console there are no credentials, so nothing may call
    S3, Jira, Exchange or the AI platform yet (it would only log sign-in errors)."""
    if s is None:
        from genie_ai.config import get_settings

        s = get_settings()
    return s.genie_auth_psid_mode == "login_user" and bool(s.passkey_map()) and not current_psid(s)


def refresh() -> None:
    from genie_ai.config import get_settings

    apply(get_settings())


def from_passkey(field: str) -> bool:
    """True when this setting's value came from Genie Auth (the console then hides it)."""
    with _lock:
        return (_status.get(field) or {}).get("state") == "ok"


def status() -> dict:
    from genie_ai.config import get_settings

    s = get_settings()
    with _lock:
        items = [{"setting": f, "passkey": st.get("passkey", ""), "state": st.get("state", "not loaded"),
                  "fetched_at": st.get("fetched_at"), "error": st.get("error", "")}
                 for f, st in sorted(_status.items())]
    return {"source": "genie_auth" if s.passkey_map() else "env", "url_set": bool(s.genie_auth_url),
            "psid_mode": s.genie_auth_psid_mode, "psid_known": bool(current_psid(s)), "secrets": items}


def reset() -> None:  # tests
    global _login_psid
    from genie_ai.connectors.genie_auth import clear_genie_auth_cache

    with _lock:
        _status.clear()
    _login_psid = None
    clear_genie_auth_cache()


def restore_login_psid() -> None:
    """After a restart nobody has signed in yet: use the newest active console session's user, if any."""
    from sqlalchemy import select

    from genie_ai.config import get_settings
    from genie_ai.db import UserSession, session_scope, utcnow

    s = get_settings()
    if s.genie_auth_psid_mode != "login_user" or not s.passkey_map() or _login_psid:
        return
    now = utcnow()
    with session_scope() as db:
        user_id = db.scalar(select(UserSession.user_id).where(UserSession.revoked.is_(False),
                                                              UserSession.expires_at > now)
                            .order_by(UserSession.last_seen.desc()).limit(1))
    if user_id:
        set_login_psid(user_id)
