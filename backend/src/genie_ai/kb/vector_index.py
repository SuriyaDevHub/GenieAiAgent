"""FAISS index stored as versioned files: data/index/v{n}/index.faiss + manifest.json.

Vectors are L2-normalised, so inner product = cosine similarity. FAISS ids are kb_documents.id.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from pathlib import Path

import faiss
import numpy as np


@dataclass
class SearchHit:
    doc_id: int
    score: float


def build_index(ids: list[int], vectors: np.ndarray) -> faiss.Index:
    if len(ids) != vectors.shape[0]:
        raise ValueError("ids and vectors differ in length")
    index = faiss.IndexIDMap2(faiss.IndexFlatIP(vectors.shape[1]))
    if ids:
        index.add_with_ids(vectors.astype(np.float32), np.array(ids, dtype=np.int64))
    return index


def save_index(index: faiss.Index, directory: Path, manifest: dict) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "index.faiss"
    faiss.write_index(index, str(path))
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {**manifest, "checksum": checksum}
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    return checksum


class ActiveIndex:
    """The index currently used for search; swapped atomically on activation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._index: faiss.Index | None = None
        self.version: int | None = None
        self.model: str | None = None

    def load(self, version: int, directory: Path, expected_checksum: str, model: str) -> None:
        path = directory / "index.faiss"
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        if checksum != expected_checksum:
            raise RuntimeError(f"Index v{version} checksum mismatch – file changed or corrupted")
        idx = faiss.read_index(str(path))
        with self._lock:
            self._index, self.version, self.model = idx, version, model

    def clear(self) -> None:
        with self._lock:
            self._index, self.version, self.model = None, None, None

    @property
    def loaded(self) -> bool:
        return self._index is not None

    @property
    def size(self) -> int:
        return int(self._index.ntotal) if self._index is not None else 0

    def search(self, vector: np.ndarray, top_k: int) -> list[SearchHit]:
        with self._lock:
            if self._index is None or self._index.ntotal == 0:
                return []
            scores, ids = self._index.search(vector.reshape(1, -1).astype(np.float32), min(top_k, self._index.ntotal))
        return [SearchHit(int(i), float(s)) for s, i in zip(scores[0], ids[0], strict=True) if i != -1]


active_index = ActiveIndex()
