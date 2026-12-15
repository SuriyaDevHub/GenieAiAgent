"""Fixed interfaces between the core service and the connector files in genie_ai/connectors/.

Connector files may be replaced by your own versions (see docs/CONNECTORS.md). They must keep the names and
signatures documented there and use only the types and errors defined here. This file belongs to the core and is
updated with every release; a change to it is always announced in the release notes.

Guardrails are applied by the core BEFORE a connector is called (masking, leak gate, token budget, allow-list),
so a replaced connector cannot bypass them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import numpy as np


# ── errors (messages must be safe to show: no secrets, no response bodies) ─────────────
class IntegrationError(Exception):
    """Jira, Microsoft Graph, S3 and other integrations: a safe, short message for the console."""


class AiAuthError(RuntimeError):
    """AI platform authentication (OpenAM / gateway / API key) failed. Safe message only."""


class ChatError(Exception):
    """The chat/completions call failed (unreachable, HTTP error, empty answer). Safe message only."""


class AuthFailed(Exception):
    """Wrong username or password (or account locked/disabled at the identity provider). Safe message only."""


# ── console sign-in (SSO) ─────────────────────────────────────────────────────────────
@dataclass
class SsoUser:
    user_id: str  # login / employee number, as the audit log should show it
    display_name: str
    authorities: list[str]  # AD groups (exact strings); the core maps them to a role
    email: str = ""  # from the token's "mail" claim, when present


# ── object storage (S3 mailbox, FAISS snapshots) ──────────────────────────────────────
@dataclass(init=False)
class ObjectInfo:
    """One stored file. `modified` may also be passed as `last_modified` / `LastModified` (boto3's name), as an
    ISO string, or without a time zone (taken as UTC)."""

    key: str
    size: int
    modified: datetime
    etag: str

    def __init__(self, key: str, size: int = 0, modified: datetime | str | None = None, etag: str = "", *,
                 last_modified: datetime | str | None = None, LastModified: datetime | str | None = None,  # noqa: N803
                 **_ignored) -> None:
        when = modified if modified is not None else last_modified if last_modified is not None else LastModified
        if isinstance(when, str):
            when = datetime.fromisoformat(when.replace("Z", "+00:00"))
        if when is None:
            when = datetime(1970, 1, 1, tzinfo=UTC)
        elif when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        self.key, self.size, self.modified, self.etag = key, int(size or 0), when, str(etag or "").strip('"')


class ObjectStore(Protocol):
    def list(self, prefix: str) -> list[ObjectInfo]: ...
    def get(self, key: str, max_bytes: int | None = None) -> bytes: ...  # max_bytes: return the LAST bytes only
    def put(self, key: str, data: bytes, content_type: str = "application/json") -> None: ...
    def exists(self, key: str) -> bool: ...


# ── embeddings ───────────────────────────────────────────────────────────────────────
class EmbeddingProvider(Protocol):
    name: str  # provider name shown in the console, e.g. "openai"
    model: str  # model name recorded with every index version
    dimensions: int
    last_usage_tokens: int  # tokens reported by the platform for the last embed() call (0 if unknown)

    def embed(self, texts: list[str]) -> np.ndarray: ...  # shape (len(texts), dimensions), float32


# ── chat / completions (GPT) ───────────────────────────────────────────────────────────
@dataclass
class ChatReply:
    content: str  # the model's text answer
    tokens_in: int = 0  # 0 = not reported (the core then estimates)
    tokens_out: int = 0


class ChatProvider(Protocol):
    model: str

    def complete(self, system: str, user: str, *, max_tokens: int, temperature: float,
                 json_mode: bool) -> ChatReply: ...  # raises ChatError / AiAuthError
