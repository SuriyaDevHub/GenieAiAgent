"""Authentication for the internal AI platform (shared by the embedding and GPT clients).

Modes (GENIE_AI_AUTH_MODE):

* ``none``       – no auth header (local_hash / tests)
* ``static``     – fixed key in GENIE_AI_API_KEY
* ``openam``     – OpenAM session token used directly as the bearer token
* ``openam_dsp`` – the platform's flow:
    1. OpenAM login with the service account  → SSO token (cached)
    2. DSP Auth token service with use case id + subscribed model name + service account user id + key
       (+ the OpenAM token)                     → access token, ONE PER MODEL (cached until shortly before expiry)
    3. OpenAI-compatible call with that access token

Field names, where the values go (JSON body / form / headers / query) and how the OpenAM token is passed are all
configurable, so the exact contract of the token service can be matched without code changes.
Secrets (OpenAM password, DSP key) never appear in logs or error messages.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import httpx

from genie_ai.config import Settings

EXPIRY_SKEW_S = 60  # refresh this many seconds before the token expires


class AiAuthError(RuntimeError):
    """Raised with a safe message (no secrets, no response bodies containing tokens)."""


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
        self._dsp: dict[str, _Cached] = {}

    # ── public ───────────────────────────────────────────────────────────────────────
    def headers(self, model: str) -> dict[str, str]:
        mode = self.s.ai_auth_mode
        extra = {k: v.format(use_case_id=self.s.dsp_use_case_id, model=model)
                 for k, v in self.s.ai_extra_headers.items()}
        if mode == "none":
            return extra
        if mode == "static":
            token = _secret(self.s.ai_api_key)
        elif mode == "openam":
            token = self._openam_token()
        else:
            token = self._dsp_token(model)
        return {self.s.ai_token_header: f"{self.s.ai_token_prefix}{token}", **extra}

    def invalidate(self, model: str | None = None, openam: bool = False) -> None:
        with self._lock:
            if model is None:
                self._dsp.clear()
            else:
                self._dsp.pop(model, None)
            if openam or self.s.ai_auth_mode == "openam":
                self._openam = None

    def describe(self) -> dict:
        """Non-secret status for the UI."""
        with self._lock:
            return {
                "mode": self.s.ai_auth_mode,
                "openam_cached": bool(self._openam and self._openam.valid()),
                "dsp_models_cached": sorted(m for m, c in self._dsp.items() if c.valid()),
            }

    # ── step 1: OpenAM ───────────────────────────────────────────────────────────────
    def _openam_token(self) -> str:
        with self._lock:
            if self._openam and self._openam.valid():
                return self._openam.value
        if not self.s.openam_auth_url:
            raise AiAuthError("GENIE_OPENAM_AUTH_URL is not set")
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

    # ── step 2: DSP Auth token service ───────────────────────────────────────────────
    def _dsp_token(self, model: str) -> str:
        with self._lock:
            c = self._dsp.get(model)
            if c and c.valid():
                return c.value
        resp = self._dsp_request(model, self._openam_token())
        if resp.status_code in (401, 403):  # OpenAM session may have expired early → log in again once
            self.invalidate(openam=True)
            resp = self._dsp_request(model, self._openam_token())
        if resp.status_code >= 400:
            raise _safe_status("DSP token service", resp)
        data = resp.json()
        token = _dig(data, self.s.dsp_token_field)
        if not token:
            raise AiAuthError(f"DSP token response has no '{self.s.dsp_token_field}' field")
        ttl = self.s.dsp_token_ttl_s
        exp = _dig(data, self.s.dsp_expires_field) if self.s.dsp_expires_field else None
        if isinstance(exp, (int, float)) or (isinstance(exp, str) and exp.isdigit()):
            exp = float(exp)
            ttl = exp - time.time() if exp > 1e9 else exp  # absolute epoch seconds or relative seconds
        with self._lock:
            self._dsp[model] = _Cached.for_ttl(str(token), ttl)
        return str(token)

    def _dsp_request(self, model: str, openam_token: str) -> httpx.Response:
        s = self.s
        if not s.dsp_token_url:
            raise AiAuthError("GENIE_DSP_TOKEN_URL is not set")
        values = {
            s.dsp_field_use_case_id: s.dsp_use_case_id,
            s.dsp_field_model: model,
            s.dsp_field_user_id: s.dsp_user_id,
            s.dsp_field_key: _secret(s.dsp_key),
        }
        values = {k: v for k, v in values.items() if k}  # a blank field name means "not sent"
        headers: dict[str, str] = {"Accept": "application/json"}
        if s.dsp_openam_token_in == "header":
            headers[s.dsp_openam_token_name] = f"{s.dsp_openam_token_prefix}{openam_token}"
        elif s.dsp_openam_token_in == "cookie":
            headers["Cookie"] = f"{s.dsp_openam_token_name}={openam_token}"
        elif s.dsp_openam_token_in == "body":
            values[s.dsp_openam_token_name] = openam_token

        kwargs: dict = {"headers": headers}
        if s.dsp_params_in == "json":
            kwargs["json"] = values
        elif s.dsp_params_in == "form":
            kwargs["data"] = values
        elif s.dsp_params_in == "query":
            kwargs["params"] = values
        else:  # headers
            headers.update(values)
        return self._send("DSP token service", s.dsp_method, s.dsp_token_url, **kwargs)

    def _send(self, step: str, method: str, url: str, **kwargs) -> httpx.Response:
        # Transport errors can echo the URL (and query-string secrets) – replace them with a safe message.
        try:
            return self.client.request(method, url, **kwargs)
        except httpx.HTTPError as e:
            raise AiAuthError(f"{step} unreachable: {type(e).__name__}") from None


_instance: AiAuth | None = None
_instance_lock = threading.Lock()


def get_ai_auth(settings: Settings) -> AiAuth:
    """Process-wide token cache so every request reuses the same OpenAM / DSP tokens."""
    global _instance
    with _instance_lock:
        if _instance is None or _instance.s is not settings:
            _instance = AiAuth(settings)
        return _instance
