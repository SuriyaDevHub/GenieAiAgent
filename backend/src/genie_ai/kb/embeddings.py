"""Embedding providers.

* ``local_hash``   – deterministic, offline, NO semantic quality. Development and tests only.
* ``openai``       – OpenAI-compatible ``POST {base_url}/embeddings``.
* ``azure_openai`` – ``POST {base_url}/openai/deployments/{model}/embeddings?api-version=…``.

All inputs must already be masked; the leak gate is re-checked here before anything is sent.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from typing import Protocol

import httpx
import numpy as np

from genie_ai.config import Settings
from genie_ai.masking.masker import LeakGate


class EmbeddingProvider(Protocol):
    name: str
    model: str
    dimensions: int

    def embed(self, texts: list[str]) -> np.ndarray: ...


def normalise(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (vectors / norms).astype(np.float32)


class LocalHashEmbedder:
    """Hashing-trick bag of words + bigrams. Similar wording → similar vectors. Not for production."""

    name = "local_hash"

    def __init__(self, dimensions: int = 1536):
        self.dimensions = dimensions
        self.model = f"local-hash-{dimensions}"

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dimensions), dtype=np.float32)
        for i, t in enumerate(texts):
            words = re.findall(r"[a-z0-9]+", t.lower())
            feats = words + [f"{a}_{b}" for a, b in zip(words, words[1:], strict=False)]
            for f in feats:
                h = int.from_bytes(hashlib.md5(f.encode()).digest()[:8], "little")
                out[i, h % self.dimensions] += 1.0 if (h >> 63) & 1 == 0 else -1.0
        return normalise(out)


class TokenProvider:
    """Bearer token for the AI platform: static key or OpenAM session token (cached)."""

    def __init__(self, settings: Settings, client: httpx.Client):
        self.s = settings
        self.client = client
        self._token: str | None = None
        self._expires = 0.0
        self._lock = threading.Lock()

    def headers(self) -> dict[str, str]:
        mode = self.s.ai_auth_mode
        if mode == "none":
            return {}
        if mode == "static":
            key = self.s.ai_api_key.get_secret_value() if self.s.ai_api_key else ""
            return {self.s.ai_token_header: f"{self.s.ai_token_prefix}{key}"}
        return {self.s.ai_token_header: f"{self.s.ai_token_prefix}{self._openam_token()}"}

    def invalidate(self) -> None:
        with self._lock:
            self._token = None

    def _openam_token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expires:
                return self._token
            resp = self.client.post(
                self.s.openam_auth_url,
                headers={
                    "X-OpenAM-Username": self.s.openam_username,
                    "X-OpenAM-Password": self.s.openam_password.get_secret_value() if self.s.openam_password else "",
                    "Content-Type": "application/json",
                    "Accept-API-Version": "resource=2.0, protocol=1.0",
                },
                json={},
            )
            resp.raise_for_status()
            token = resp.json().get(self.s.openam_token_field)
            if not token:
                raise RuntimeError(f"OpenAM response has no '{self.s.openam_token_field}' field")
            self._token = token
            self._expires = time.time() + self.s.openam_token_ttl_s
            return token


class HttpEmbedder:
    def __init__(self, settings: Settings):
        self.s = settings
        self.name = settings.embedding_provider
        self.model = settings.embedding_model
        self.dimensions = settings.embedding_dimensions
        verify: bool | str = settings.ca_bundle or settings.verify_tls
        self.client = httpx.Client(timeout=settings.embedding_timeout_s, verify=verify)
        self.tokens = TokenProvider(settings, self.client)
        self.leak_gate = LeakGate()

    def _url(self) -> str:
        base = self.s.embedding_base_url.rstrip("/")
        if self.name == "azure_openai":
            return f"{base}/openai/deployments/{self.model}/embeddings?api-version={self.s.embedding_api_version}"
        return f"{base}/embeddings"

    def embed(self, texts: list[str]) -> np.ndarray:
        for t in texts:
            self.leak_gate.check(t)  # fail closed – never send unmasked data
        body: dict = {"input": texts}
        if self.name == "openai":
            body["model"] = self.model
        if self.dimensions and "text-embedding-3" in self.model:
            body["dimensions"] = self.dimensions
        delay = 1.0
        for attempt in range(self.s.embedding_max_retries + 1):
            try:
                resp = self.client.post(self._url(), json=body, headers=self.tokens.headers())
                if resp.status_code == 401 and attempt == 0:
                    self.tokens.invalidate()
                    continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError("retryable", request=resp.request, response=resp)
                resp.raise_for_status()
                data = sorted(resp.json()["data"], key=lambda d: d["index"])
                vecs = np.array([d["embedding"] for d in data], dtype=np.float32)
                if vecs.shape[1] != self.dimensions:
                    raise RuntimeError(
                        f"Embedding dimension {vecs.shape[1]} != configured {self.dimensions} – fix GENIE_EMBEDDING_DIMENSIONS"
                    )
                return normalise(vecs)
            except (httpx.TransportError, httpx.HTTPStatusError):
                if attempt >= self.s.embedding_max_retries:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 20)
        raise RuntimeError("unreachable")


def get_embedder(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_provider == "local_hash":
        return LocalHashEmbedder(settings.embedding_dimensions)
    if not settings.embedding_base_url:
        raise RuntimeError("GENIE_EMBEDDING_BASE_URL is required for the AI platform embedding provider")
    return HttpEmbedder(settings)
