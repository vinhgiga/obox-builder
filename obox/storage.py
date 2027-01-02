from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from .settings import Settings, build_backend

__all__ = [
    "LocalStorage",
    "S3Storage",
    "StorageBackend",
    "build_storage_backend",
    "parse_size",
]

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(b|kb|mb|gb|tb)?\s*$", re.IGNORECASE)
_SIZE_MULT = {
    "": 1,
    "b": 1,
    "kb": 1024,
    "mb": 1024 * 1024,
    "gb": 1024 * 1024 * 1024,
    "tb": 1024 * 1024 * 1024 * 1024,
}


def parse_size(value: int | str) -> int:
    """Parse a byte size from an int or human string like '5MB', '500KB'."""
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"Size must be non-negative, got {value}")
        return value
    match = _SIZE_RE.match(value)
    if not match:
        raise ValueError(f"Invalid size specification {value!r}")
    amount = float(match.group(1))
    unit = (match.group(2) or "").lower()
    return int(amount * _SIZE_MULT[unit])


class StorageBackend:
    """Abstract async file storage backend (§25)."""

    async def save(self, key: str, data: bytes, content_type: str = "") -> str:
        raise NotImplementedError

    async def read(self, key: str) -> bytes:
        raise NotImplementedError

    async def delete(self, key: str) -> None:
        raise NotImplementedError

    async def exists(self, key: str) -> bool:
        raise NotImplementedError

    def local_path(self, key: str) -> Path | None:
        return None


class LocalStorage(StorageBackend):
    """Local filesystem storage rooted at MEDIA_ROOT."""

    def __init__(self, root: Path | str = Path("media")) -> None:
        self.root = Path(root)

    def _resolve(self, key: str) -> Path:
        clean = key.lstrip("/")
        target = (self.root / clean).resolve()
        root_resolved = self.root.resolve()
        if not target.is_relative_to(root_resolved):
            raise ValueError(f"Unsafe storage key {key!r}")
        return target

    def local_path(self, key: str) -> Path | None:
        return self._resolve(key)

    async def save(self, key: str, data: bytes, content_type: str = "") -> str:
        dest = self._resolve(key)

        def _write() -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        await asyncio.to_thread(_write)
        return key

    async def read(self, key: str) -> bytes:
        return await asyncio.to_thread(self._resolve(key).read_bytes)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._resolve(key).unlink, True)

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._resolve(key).is_file)


class S3Storage(StorageBackend):
    """Optional S3-compatible storage backend (uses boto3 in a worker thread)."""

    def __init__(
        self,
        bucket: str,
        *,
        prefix: str = "",
        endpoint_url: str | None = None,
        region_name: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
    ) -> None:
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.endpoint_url = endpoint_url
        self.region_name = region_name
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self._client: Any = None

    def _key(self, key: str) -> str:
        clean = key.lstrip("/")
        return f"{self.prefix}/{clean}" if self.prefix else clean

    def _get_client(self) -> Any:
        if self._client is None:
            boto3_mod: Any = __import__("boto3")
            self._client = boto3_mod.client(
                "s3",
                endpoint_url=self.endpoint_url,
                region_name=self.region_name,
                aws_access_key_id=self.access_key_id,
                aws_secret_access_key=self.secret_access_key,
            )
        return self._client

    async def save(self, key: str, data: bytes, content_type: str = "") -> str:
        extra = {"ContentType": content_type} if content_type else {}
        await asyncio.to_thread(
            lambda: self._get_client().put_object(
                Bucket=self.bucket, Key=self._key(key), Body=data, **extra
            )
        )
        return key

    async def read(self, key: str) -> bytes:
        return await asyncio.to_thread(
            lambda: bytes(
                self._get_client().get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read()
            )
        )

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(
            lambda: self._get_client().delete_object(Bucket=self.bucket, Key=self._key(key))
        )

    async def exists(self, key: str) -> bool:
        def _head() -> bool:
            try:
                self._get_client().head_object(Bucket=self.bucket, Key=self._key(key))
            except Exception:  # noqa: BLE001
                return False
            return True

        return await asyncio.to_thread(_head)


def build_storage_backend(settings: Settings) -> StorageBackend:
    spec = settings.STORAGE_BACKEND
    if spec == "local":
        return LocalStorage(settings.MEDIA_ROOT)
    backend = build_backend(spec)
    if not isinstance(backend, StorageBackend):
        raise TypeError("STORAGE_BACKEND must extend obox.storage.StorageBackend")
    return backend
