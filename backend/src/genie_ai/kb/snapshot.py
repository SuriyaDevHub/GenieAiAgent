"""FAISS index snapshots in the object store: faiss/v{n}/index.faiss + manifest.json.

The local folder data/index/v{n} stays the working copy. The snapshot lets a rebuilt or replaced server get its
index back without embedding again (no AI cost) and gives the go/no-go pack a record of every index version.
Only masked ticket embeddings are in the index – no raw identifiers. The store prefix (uat/ or empty) keeps UAT
and PROD apart; S3 objects are written with server-side encryption.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from genie_ai.config import get_settings
from genie_ai.connectors.storage import get_store

log = logging.getLogger(__name__)
INDEX_FILE, MANIFEST_FILE = "index.faiss", "manifest.json"


class SnapshotError(Exception):
    pass


def snapshot_key(version: int, name: str = INDEX_FILE) -> str:
    return f"faiss/v{version}/{name}"


def upload(version: int, directory: Path) -> dict:
    """Copy one local index version to the store. The manifest goes last, so its presence means 'complete'."""
    store = get_store(get_settings())
    data = (directory / INDEX_FILE).read_bytes()
    store.put(snapshot_key(version), data, content_type="application/octet-stream")
    store.put(snapshot_key(version, MANIFEST_FILE), (directory / MANIFEST_FILE).read_bytes())
    return {"version": version, "key": snapshot_key(version), "bytes": len(data)}


def exists(version: int) -> bool:
    try:
        return get_store(get_settings()).exists(snapshot_key(version, MANIFEST_FILE))
    except Exception as e:  # noqa: BLE001 – listing must not fail because S3 is unreachable
        log.info("snapshot check v%s failed: %s", version, type(e).__name__)
        return False


def restore(version: int, directory: Path, expected_checksum: str) -> None:
    """Download a snapshot into directory, refusing it unless it matches the checksum recorded in SQL."""
    store = get_store(get_settings())
    try:
        manifest = store.get(snapshot_key(version, MANIFEST_FILE))
        data = store.get(snapshot_key(version))
    except Exception as e:  # noqa: BLE001
        raise SnapshotError(f"no snapshot for v{version} ({type(e).__name__})") from e
    if hashlib.sha256(data).hexdigest() != expected_checksum:
        raise SnapshotError(f"snapshot v{version} checksum does not match the database – not used")
    if json.loads(manifest).get("checksum") != expected_checksum:
        raise SnapshotError(f"snapshot v{version} manifest does not match the database – not used")
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / (INDEX_FILE + ".part")
    tmp.write_bytes(data)
    tmp.replace(directory / INDEX_FILE)
    (directory / MANIFEST_FILE).write_bytes(manifest)
    log.info("index v%s restored from snapshot", version)


def local_ok(directory: Path, expected_checksum: str) -> bool:
    path = directory / INDEX_FILE
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected_checksum
