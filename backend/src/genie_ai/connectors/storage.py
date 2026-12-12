"""Object storage for the S3 mailbox (TECHNICAL_WORKFLOW §7.1).

``LocalStore`` mirrors the S3 layout in a folder for development and tests; ``S3Store`` is used in UAT/PROD with
credentials from the default AWS chain (IAM role / profile) – never from config files.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from genie_ai.config import Settings
from genie_ai.contracts import ObjectInfo, ObjectStore

KEY_RE = re.compile(r"^[A-Za-z0-9!_.*'()/ &,+=@-]+$")  # S3 'safe' + common characters in Genie folder names


def _check_key(key: str) -> str:
    if not key or ".." in key or key.startswith("/") or not KEY_RE.match(key):
        raise ValueError("invalid object key")
    return key


class LocalStore:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / _check_key(key)

    def list(self, prefix: str) -> list[ObjectInfo]:
        out = []
        for p in sorted(self.root.rglob("*")):
            if not p.is_file():
                continue
            key = p.relative_to(self.root).as_posix()
            if key.startswith(prefix):
                st = p.stat()
                out.append(ObjectInfo(key, st.st_size, datetime.fromtimestamp(st.st_mtime, UTC), str(st.st_mtime_ns)))
        return out

    def list_folders(self, prefix: str) -> list[str]:
        d = self.root / prefix if prefix else self.root
        return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []

    def get(self, key: str, max_bytes: int | None = None) -> bytes:
        p = self._path(key)
        size = p.stat().st_size
        with p.open("rb") as f:
            if max_bytes and size > max_bytes:
                f.seek(size - max_bytes)
            return f.read()

    def put(self, key: str, data: bytes, content_type: str = "application/json") -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()


class S3Store:
    def __init__(self, settings: Settings):
        import boto3

        if not settings.s3_bucket:
            raise RuntimeError("GENIE_S3_BUCKET is required when GENIE_STORAGE_BACKEND=s3")
        self.bucket = settings.s3_bucket
        self.prefix = settings.s3_prefix
        verify = settings.ca_bundle or settings.verify_tls
        keys = {}
        if settings.s3_access_key_id and settings.s3_secret_access_key:  # e.g. from Genie Auth passkeys
            keys = {"aws_access_key_id": settings.s3_access_key_id.get_secret_value(),
                    "aws_secret_access_key": settings.s3_secret_access_key.get_secret_value()}
        self.s3 = boto3.client("s3", region_name=settings.s3_region, endpoint_url=settings.s3_endpoint_url,
                               verify=verify, **keys)

    def _k(self, key: str) -> str:
        return self.prefix + _check_key(key)

    def list(self, prefix: str) -> list[ObjectInfo]:
        out = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self.prefix + prefix):
            for o in page.get("Contents", []):
                out.append(ObjectInfo(o["Key"][len(self.prefix):], o["Size"], o["LastModified"],
                                      o.get("ETag", "").strip('"')))
        return out

    def list_folders(self, prefix: str) -> list[str]:
        """Sub-folder names directly below prefix (one level; optional – speeds up the log scan)."""
        out = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self.prefix + prefix,
                                                                       Delimiter="/"):
            for p in page.get("CommonPrefixes", []):
                out.append(p["Prefix"][len(self.prefix + prefix):].rstrip("/"))
        return out

    def get(self, key: str, max_bytes: int | None = None) -> bytes:
        kwargs = {"Bucket": self.bucket, "Key": self._k(key)}
        if max_bytes:
            head = self.s3.head_object(**kwargs)
            if head["ContentLength"] > max_bytes:
                kwargs["Range"] = f"bytes=-{max_bytes}"
        return self.s3.get_object(**kwargs)["Body"].read()

    def put(self, key: str, data: bytes, content_type: str = "application/json") -> None:
        self.s3.put_object(Bucket=self.bucket, Key=self._k(key), Body=data, ContentType=content_type,
                           ServerSideEncryption="AES256")

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.s3.head_object(Bucket=self.bucket, Key=self._k(key))
            return True
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise


_store: ObjectStore | None = None


def get_store(settings: Settings) -> ObjectStore:
    global _store
    if _store is None:
        _store = S3Store(settings) if settings.storage_backend == "s3" else LocalStore(settings.data_dir / "objectstore")
    return _store


_log_store: ObjectStore | None = None


def get_log_store(settings: Settings) -> ObjectStore:
    """Where the Genie bot logs are (read only): GENIE_S3_LOG_BUCKET with the same keys, else the main store."""
    global _log_store
    if settings.storage_backend != "s3" or not settings.s3_log_bucket or settings.s3_log_bucket == settings.s3_bucket:
        return get_store(settings)
    if _log_store is None:
        _log_store = S3Store(settings.model_copy(update={"s3_bucket": settings.s3_log_bucket, "s3_prefix": ""}))
    return _log_store


def reset_store() -> None:
    global _store, _log_store
    _store = _log_store = None
