"""Where encrypted file objects live when STORAGE_BACKEND is not "database": a private folder (development and
tests only) or any S3-compatible bucket. The store knows nothing about patients, tenants' rules or encryption:
file_store hands it an opaque server-made key (``<tenant>/<32 hex>``) and bytes that are already encrypted.
No URLs are ever made: objects are read only by this application, through the authenticated download route.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import time
from functools import lru_cache
from pathlib import Path

from .file_crypto import StorageError

log = logging.getLogger("medibytes.object_store")

# <tenant id>/<128-bit random id>. Anything else is refused before it can reach a path or a bucket.
OBJECT_KEY_RE = re.compile(r"[A-Za-z0-9_-]{1,32}/[0-9a-f]{32}")


def new_object_key(tenant_id: str) -> str:
    key = f"{tenant_id}/{secrets.token_hex(16)}"
    if not OBJECT_KEY_RE.fullmatch(key):
        raise StorageError("The hospital id cannot be used in a storage key")
    return key


def _check(key: str) -> str:
    if not OBJECT_KEY_RE.fullmatch(key or ""):
        raise StorageError("Not a valid storage key")
    return key


class FilesystemStore:
    """A folder on this machine. Development and tests only: production refuses it at start-up."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        return self.root / _check(key)  # the key shape (one folder, hex name) already rules out any way out of the root

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            for attempt in range(5):  # Windows can refuse a folder or a replace that another writer is touching: retry briefly
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with open(tmp, "wb") as handle:
                        handle.write(data)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(tmp, path)  # readers see the old object or the new one, never half of one
                    return
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02 * (attempt + 1))
        except OSError:
            tmp.unlink(missing_ok=True)
            raise StorageError("The file store could not write the file") from None

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError:
            raise StorageError("The stored file is missing") from None
        except OSError:
            raise StorageError("The file store could not read the file") from None

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError:
            raise StorageError("The file store could not delete the file") from None

    def keys(self) -> list[str]:
        return sorted(f"{p.parent.name}/{p.name}" for p in self.root.glob("*/*") if OBJECT_KEY_RE.fullmatch(f"{p.parent.name}/{p.name}"))


class S3Store:
    """Any S3-compatible bucket, over the standard protocol (path-style addressing when an endpoint URL is set)."""

    def __init__(self, endpoint_url: str, bucket: str, region: str, access_key_id: str, secret_access_key: str):
        import boto3  # only needed (and installed) when STORAGE_BACKEND=s3
        from botocore.config import Config

        self.bucket = bucket
        self.client = boto3.client(
            "s3", endpoint_url=endpoint_url or None, region_name=region or None,
            aws_access_key_id=access_key_id, aws_secret_access_key=secret_access_key,
            config=Config(s3={"addressing_style": "path"} if endpoint_url else {}, retries={"max_attempts": 3, "mode": "standard"},
                          connect_timeout=5, read_timeout=60),
        )

    def _call(self, action: str, fn):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return fn()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}:
                raise StorageError("The stored file is missing") from None
            log.warning("Object store %s failed: %s", action, exc.response.get("Error", {}).get("Code"))
            raise StorageError(f"The file store could not {action} the file") from None
        except BotoCoreError:
            log.warning("Object store %s failed: connection or configuration error", action)
            raise StorageError(f"The file store could not {action} the file") from None

    def put(self, key: str, data: bytes) -> None:
        self._call("write", lambda: self.client.put_object(Bucket=self.bucket, Key=_check(key), Body=data))

    def get(self, key: str) -> bytes:
        return self._call("read", lambda: self.client.get_object(Bucket=self.bucket, Key=_check(key))["Body"].read())

    def delete(self, key: str) -> None:
        self._call("delete", lambda: self.client.delete_object(Bucket=self.bucket, Key=_check(key)))

    def keys(self) -> list[str]:
        out: list[str] = []
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket):
            out.extend(item["Key"] for item in page.get("Contents", []))
        return sorted(out)


@lru_cache(maxsize=8)
def _s3(endpoint_url: str, bucket: str, region: str, access_key_id: str, secret_access_key: str) -> S3Store:
    return S3Store(endpoint_url, bucket, region, access_key_id, secret_access_key)


def store_for(config):
    """The configured store, or None for the database backend."""
    if config.storage_backend == "filesystem":
        return FilesystemStore(config.filesystem_root)
    if config.storage_backend == "s3":
        return _s3(config.s3_endpoint_url, config.s3_bucket, config.s3_region, config.s3_access_key_id, config.s3_secret_access_key)
    return None
