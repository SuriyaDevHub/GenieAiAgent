"""Genie Auth client – credentials by passkey (same calls as the Threshold-Dashboard GenieAuthClient).

    GET {base}/UserAuthData/GetToken?UserPSID=<psid>            → short-lived token (cached token_ttl)
    GET {base}/UserAuthData/PassValue?PassKey=<name>  Bearer token → the secret value (cached passvalue_ttl)
    A 401 on PassValue fetches a new token and retries once.

Differences from the Threshold copy, on purpose:
  - TLS is verified (GENIE_CA_BUNDLE / GENIE_VERIFY_TLS) – a fake server must not be able to hand out secrets.
  - Neither the PSID nor any value is logged; errors carry the HTTP status only.
  - It is given the settings instead of calling get_settings(): it runs while the settings are being loaded.

Replace this file with your own version if your Genie Auth differs; keep get_genie_auth_client(settings, psid)
returning an object with get_pass_value(passkey) -> str and clear_cache().
"""

from __future__ import annotations

import threading
import time

import httpx

from genie_ai.connectors import http as _http
from genie_ai.contracts import IntegrationError


class GenieAuthClient:
    def __init__(self, base_url: str, psid: str, *, timeout: float = 10.0, verify: bool | str = True,
                 token_ttl: int = 1200, passvalue_ttl: int = 43200, token_params: dict[str, str] | None = None):
        self.base_url = base_url.rstrip("/")
        self.psid = psid
        self.timeout, self.verify = timeout, verify
        self.token_ttl, self.passvalue_ttl = token_ttl, passvalue_ttl
        self.token_params = dict(token_params or {})
        self._lock = threading.Lock()
        self._token: str | None = None
        self._token_expiry = 0.0
        self._pass_cache: dict[str, tuple[str, float]] = {}

    def _client(self) -> httpx.Client:
        if _http._test_transport is not None:  # noqa: SLF001 – tests inject a fake server
            return httpx.Client(timeout=self.timeout, transport=_http._test_transport)  # noqa: SLF001
        return httpx.Client(timeout=self.timeout, verify=self.verify)

    @staticmethod
    def _value(r: httpx.Response) -> str:
        v = r.json() if "json" in (r.headers.get("Content-Type") or "").lower() else r.text
        return str(v).strip().strip('"')

    def _get_token(self) -> str:
        with self._client() as c:
            r = c.get(f"{self.base_url}/UserAuthData/GetToken", params={"UserPSID": self.psid, **self.token_params})
        if r.status_code != 200:
            raise IntegrationError(f"Genie Auth GetToken returned HTTP {r.status_code}")
        token = self._value(r)
        if not token:
            raise IntegrationError("Genie Auth GetToken returned an empty token")
        return token

    def _ensure_token(self, refresh: bool = False) -> str:
        with self._lock:
            if refresh or not self._token or time.time() >= self._token_expiry:
                self._token = self._get_token()
                self._token_expiry = time.time() + self.token_ttl
            return self._token

    def clear_cache(self) -> None:
        with self._lock:
            self._token, self._token_expiry = None, 0.0
            self._pass_cache.clear()

    def get_pass_value(self, passkey: str) -> str:
        if not passkey:
            raise ValueError("passkey is required")
        now = time.time()
        with self._lock:
            hit = self._pass_cache.get(passkey)
            if hit and now < hit[1]:
                return hit[0]
        url = f"{self.base_url}/UserAuthData/PassValue"
        token = self._ensure_token()
        with self._client() as c:
            r = c.get(url, params={"PassKey": passkey}, headers={"Authorization": f"Bearer {token}"})
            if r.status_code == 401:
                token = self._ensure_token(refresh=True)
                r = c.get(url, params={"PassKey": passkey}, headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            raise IntegrationError(f"Genie Auth PassValue for passkey '{passkey}' returned HTTP {r.status_code}")
        value = self._value(r)
        if not value:
            raise IntegrationError(f"Genie Auth returned an empty value for passkey '{passkey}'")
        with self._lock:
            self._pass_cache[passkey] = (value, now + self.passvalue_ttl)
        return value


_clients: dict[tuple[str, str], GenieAuthClient] = {}
_clients_lock = threading.Lock()


def get_genie_auth_client(settings, psid: str) -> GenieAuthClient:
    """One client per (URL, PSID), so its token and value caches are reused."""
    key = (settings.genie_auth_url, psid)
    with _clients_lock:
        if key not in _clients:
            _clients[key] = GenieAuthClient(
                settings.genie_auth_url, psid, timeout=settings.genie_auth_timeout_s,
                verify=settings.ca_bundle or settings.verify_tls, token_ttl=settings.genie_auth_token_ttl_s,
                passvalue_ttl=settings.genie_auth_passvalue_ttl_s, token_params=settings.genie_auth_token_params)
        return _clients[key]


def clear_genie_auth_cache() -> None:
    with _clients_lock:
        _clients.clear()
