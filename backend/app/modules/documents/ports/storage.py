"""Pure byte-stream StoragePort contract (ADR-004). Authorization belongs in domain services."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO, Protocol


class StorageError(RuntimeError):
    pass


class StorageObjectNotFoundError(StorageError):
    pass


class StoragePayloadTooLargeError(StorageError):
    pass


@dataclass(frozen=True)
class StoredObjectMeta:
    key: str
    byte_size: int
    sha256_hex: str


class StoragePort(Protocol):
    def put_stream(
        self,
        key: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
    ) -> StoredObjectMeta: ...

    def put_stream_exclusive(
        self,
        key: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
    ) -> StoredObjectMeta: ...

    def stat(self, key: str) -> int: ...

    def open_range_stream(
        self,
        key: str,
        *,
        start: int,
        end: int,
        chunk_size: int = 65536,
    ) -> Iterator[bytes]: ...

    def delete(self, key: str) -> None: ...

    def health_check(self) -> bool: ...
