"""Embedding providers.

* ``local_hash``   – deterministic, offline, NO semantic quality. Development and tests only.
* ``openai``       – OpenAI-compatible ``POST {base_url}/embeddings``.
* ``azure_openai`` – ``POST {base_url}/openai/deployments/{model}/embeddings?api-version=…``.

All inputs must already be masked; the leak gate is re-checked here before anything is sent.
"""

from __future__ import annotations

import hashlib
import re
import time
from typing import Protocol

import httpx
import numpy as np

from genie_ai.ai_auth import get_ai_auth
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


class HttpEmbedder:
    def __init__(self, settings: Settings):
        self.s = settings
        self.name = settings.embedding_provider
        self.model = settings.embedding_model
        self.dimensions = settings.embedding_dimensions
        verify: bool | str = settings.ca_bundle or settings.verify_tls
        self.client = httpx.Client(timeout=settings.embedding_timeout_s, verify=verify)
        self.auth = get_ai_auth(settings)
        self.last_usage_tokens = 0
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
                resp = self.client.post(self._url(), json=body, headers=self.auth.headers(self.model))
                if resp.status_code == 401 and attempt == 0:
                    self.auth.invalidate(self.model)  # token expired early → fetch a new one once
                    continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError("retryable", request=resp.request, response=resp)
                resp.raise_for_status()
                payload = resp.json()
                self.last_usage_tokens = int((payload.get("usage") or {}).get("prompt_tokens") or 0)
                data = sorted(payload["data"], key=lambda d: d["index"])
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
