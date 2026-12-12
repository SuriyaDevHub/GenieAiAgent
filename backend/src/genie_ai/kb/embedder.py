"""Core wrapper around the embedding connector: leak gate before the call, shape check after it.

Every caller uses get_embedder() from here, never the connector directly, so a replaced connector
(genie_ai/connectors/embeddings.py) cannot send unmasked text or return vectors of the wrong size.
"""

from __future__ import annotations

import numpy as np

from genie_ai.config import Settings
from genie_ai.connectors import embeddings as connector
from genie_ai.contracts import EmbeddingProvider
from genie_ai.masking.masker import LeakGate, get_masker


class GuardedEmbedder:
    def __init__(self, inner: EmbeddingProvider):
        self.inner = inner
        self.gate = LeakGate(get_masker())

    @property
    def name(self) -> str:
        return self.inner.name

    @property
    def model(self) -> str:
        return self.inner.model

    @property
    def dimensions(self) -> int:
        return self.inner.dimensions

    @property
    def last_usage_tokens(self) -> int:
        return int(getattr(self.inner, "last_usage_tokens", 0) or 0)

    def embed(self, texts: list[str]) -> np.ndarray:
        for t in texts:
            self.gate.check(t)  # fail closed – never send unmasked text
        vecs = np.asarray(self.inner.embed(texts), dtype=np.float32)
        if vecs.shape != (len(texts), self.dimensions):
            raise ValueError(f"embedding connector returned shape {vecs.shape}, expected {(len(texts), self.dimensions)}")
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return (vecs / norms).astype(np.float32)  # cosine similarity needs unit vectors


def get_embedder(settings: Settings) -> GuardedEmbedder:
    return GuardedEmbedder(connector.get_embedder(settings))
