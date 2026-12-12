"""Shared outbound HTTP client factory (internal CA bundle, timeouts; a test transport can be injected)."""

from __future__ import annotations

import httpx

from genie_ai.config import get_settings
from genie_ai.contracts import IntegrationError

_test_transport: httpx.BaseTransport | None = None


def set_test_transport(transport: httpx.BaseTransport | None) -> None:
    global _test_transport
    _test_transport = transport


def make_client(timeout: float) -> httpx.Client:
    s = get_settings()
    if _test_transport is not None:
        return httpx.Client(timeout=timeout, transport=_test_transport)
    return httpx.Client(timeout=timeout, verify=s.ca_bundle or s.verify_tls)


def safe_error(service: str, r: httpx.Response) -> IntegrationError:
    hint = {400: "request rejected (check field values)", 401: "authentication failed", 403: "permission denied",
            404: "not found (check URL / project / mailbox)", 429: "rate limited"}.get(r.status_code, "")
    return IntegrationError(f"{service} returned HTTP {r.status_code}{': ' + hint if hint else ''}")
