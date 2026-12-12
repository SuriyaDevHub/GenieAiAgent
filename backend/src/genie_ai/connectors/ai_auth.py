"""Authentication for the internal AI platform (shared by the embedding and GPT clients).

Modes (GENIE_AI_AUTH_MODE):

* ``none``       – no auth header (local_hash / tests)
* ``static``     – fixed key in GENIE_AI_API_KEY
* ``openam``     – OpenAM service-account login (GENIE_OPENAM_*) → token, cached for GENIE_OPENAM_TOKEN_TTL_S and
                   sent as GENIE_AI_TOKEN_HEADER / GENIE_AI_TOKEN_PREFIX on every model call

GENIE_AI_EXTRA_HEADERS may use {use_case_id} (GENIE_AI_USER) and {model}. If your platform needs the JWT translator
(GENIE_GATEWAY_FQDN / GENIE_GATEWAY_JWT_VERSION), replace this file with your gateway version.
The OpenAM password never appears in logs or error messages.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import httpx

from genie_ai.config import Settings
from genie_ai.contracts import AiAuthError

EXPIRY_SKEW_S = 60  # refresh this many seconds before the token expires


@dataclass
class _Cached:
    value: str
    refresh_at: float

    @classmethod
    def for_ttl(cls, value: str, ttl_s: float) -> _Cached:
        # refresh at 80 % of the lifetime, and never later than EXPIRY_SKEW_S before expiry
        ttl_s = max(ttl_s, 0.0)
        return cls(value, time.time() + ttl_s - min(EXPIRY_SKEW_S, ttl_s * 0.2))

    def valid(self) -> bool:
        return time.time() < self.refresh_at


def _secret(v) -> str:
    return v.get_secret_value() if v is not None else ""


def _dig(data: dict, path: str):
    """Read 'a.b.c' from nested JSON."""
    cur = data
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _safe_status(step: str, resp: httpx.Response) -> AiAuthError:
    return AiAuthError(f"{step} failed: HTTP {resp.status_code} {resp.reason_phrase}")


class AiAuth:
    """Thread-safe token provider. One instance per process (see get_ai_auth)."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.s = settings
        self.client = client or httpx.Client(timeout=settings.embedding_timeout_s,
                                             verify=settings.ca_bundle or settings.verify_tls)
        self._lock = threading.Lock()
        self._openam: _Cached | None = None

    # ── public ───────────────────────────────────────────────────────────────────────
    def headers(self, model: str) -> dict[str, str]:
        mode = self.s.ai_auth_mode
        extra = {k: v.format(use_case_id=self.s.ai_user, model=model) for k, v in self.s.ai_extra_headers.items()}
        if mode == "none":
            return extra
        token = _secret(self.s.ai_api_key) if mode == "static" else self._openam_token()
        return {self.s.ai_token_header: f"{self.s.ai_token_prefix}{token}", **extra}

    def invalidate(self, model: str | None = None, openam: bool = True) -> None:
        """A model call got 401: forget the token so the next call logs in again."""
        with self._lock:
            self._openam = None

    def describe(self) -> dict:
        """Non-secret status for the UI."""
        with self._lock:
            return {"mode": self.s.ai_auth_mode, "openam_cached": bool(self._openam and self._openam.valid()),
                    "ai_user": self.s.ai_user}

    # ── OpenAM login ─────────────────────────────────────────────────────────────────
    def _openam_token(self) -> str:
        with self._lock:
            if self._openam and self._openam.valid():
                return self._openam.value
        if not self.s.openam_auth_url:
            raise AiAuthError("GENIE_OPENAM_AUTH_URL is not set")
        if self.s.openam_password is None:
            raise AiAuthError("OpenAM password not loaded (GENIE_OPENAM_PASSKEY via Genie Auth – has someone signed in?)")
        resp = self._send("OpenAM login", "POST", self.s.openam_auth_url,
            headers={
                "X-OpenAM-Username": self.s.openam_username,
                "X-OpenAM-Password": _secret(self.s.openam_password),
                "Content-Type": "application/json",
                "Accept-API-Version": "resource=2.0, protocol=1.0",
            },
            json={},
        )
        if resp.status_code >= 400:
            raise _safe_status("OpenAM login", resp)
        token = _dig(resp.json(), self.s.openam_token_field)
        if not token:
            raise AiAuthError(f"OpenAM response has no '{self.s.openam_token_field}' field")
        with self._lock:
            self._openam = _Cached.for_ttl(str(token), self.s.openam_token_ttl_s)
        return str(token)

    def _send(self, step: str, method: str, url: str, **kwargs) -> httpx.Response:
        # Transport errors can echo the URL (and query-string secrets) – replace them with a safe message.
        try:
            return self.client.request(method, url, **kwargs)
        except httpx.HTTPError as e:
            raise AiAuthError(f"{step} unreachable: {type(e).__name__}") from None


_instance: AiAuth | None = None
_instance_lock = threading.Lock()


def get_ai_auth(settings: Settings) -> AiAuth:
    """Process-wide token cache so every request reuses the same OpenAM token."""
    global _instance
    with _instance_lock:
        if _instance is None or _instance.s is not settings:
            _instance = AiAuth(settings)
        return _instance
