"""LocalFSBackend: atomic same-FS publish, path traversal defense, bounded Range streaming."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from app.modules.documents.ports.storage import (
    StorageError,
    StorageObjectNotFoundError,
    StoragePayloadTooLargeError,
    StoredObjectMeta,
)

_SAFE_KEY_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9/_.-]*$")


class LocalFSBackend:
    def __init__(self, root_dir: str | Path) -> None:
        self._root = Path(root_dir).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        return self._root

    def _resolve_safe(self, key: str) -> Path:
        if not key or ".." in key.split("/") or "\\" in key or not _SAFE_KEY_RE.match(key):
            raise StorageError("Invalid storage object key")
        target = (self._root / key).resolve()
        try:
            target.relative_to(self._root)
        except ValueError as exc:
            raise StorageError("Storage path escape detected") from exc
        if target.is_symlink():
            raise StorageError("Symlink storage targets are forbidden")
        return target

    def put_stream(
        self,
        key: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
    ) -> StoredObjectMeta:
        target = self._resolve_safe(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        total = 0
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=".upload-", suffix=".tmp", delete=False
            ) as tmp:
                tmp_path = Path(tmp.name)
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise StoragePayloadTooLargeError(
                            f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes"
                        )
                    hasher.update(chunk)
                    tmp.write(chunk)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
            if os.name == "posix":
                dir_fd = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            return StoredObjectMeta(key=key, byte_size=total, sha256_hex=hasher.hexdigest())
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def put_stream_exclusive(
        self,
        key: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
    ) -> StoredObjectMeta:
        """Atomic create-only immutable publish (Finding #15): writes & fsyncs temp file first,
        then links exclusively (`os.link`) so a hard crash never leaves partial bytes at target.
        """
        target = self._resolve_safe(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = stream.read(max_bytes + 1)
        if len(payload) > max_bytes:
            raise StoragePayloadTooLargeError(
                f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes"
            )
        digest = hashlib.sha256(payload).hexdigest()
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=".immutable-", suffix=".tmp", delete=False
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            try:
                os.link(tmp_path, target)
            except FileExistsError:
                existing_bytes = target.read_bytes()
                existing_sha = hashlib.sha256(existing_bytes).hexdigest()
                if existing_sha != digest:
                    raise StorageError(
                        f"Immutable storage key conflict for {key}: existing hash {existing_sha} != {digest}"
                    ) from None
                return StoredObjectMeta(key=key, byte_size=len(existing_bytes), sha256_hex=existing_sha)
            if os.name == "posix":
                dir_fd = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            return StoredObjectMeta(key=key, byte_size=len(payload), sha256_hex=digest)
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def stat(self, key: str) -> int:
        target = self._resolve_safe(key)
        if not target.is_file():
            raise StorageObjectNotFoundError(f"Object not found: {key}")
        return target.stat().st_size

    def open_range_stream(
        self,
        key: str,
        *,
        start: int,
        end: int,
        chunk_size: int = 65536,
    ) -> Iterator[bytes]:
        target = self._resolve_safe(key)
        if not target.is_file():
            raise StorageObjectNotFoundError(f"Object not found: {key}")

        def _gen() -> Iterator[bytes]:
            remaining = max(0, end - start + 1)
            with target.open("rb") as fh:
                fh.seek(start)
                while remaining > 0:
                    data = fh.read(min(chunk_size, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    yield data

        return _gen()

    def delete(self, key: str) -> None:
        target = self._resolve_safe(key)
        target.unlink(missing_ok=True)

    def health_check(self) -> bool:
        return self._root.is_dir() and os.access(self._root, os.R_OK | os.W_OK)

    def write_probe(self, probe_id: str, payload: bytes) -> str:
        key = f"probes/{probe_id}.txt"
        target = self._resolve_safe(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp_name = tmp.name
        os.replace(tmp_name, target)
        return key

    def read_probe(self, key: str) -> bytes:
        target = self._resolve_safe(key)
        if not target.is_file():
            raise StorageObjectNotFoundError(key)
        return target.read_bytes()
