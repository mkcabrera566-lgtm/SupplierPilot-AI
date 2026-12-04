"""S3CompatibleBackend using boto3 with single-Range passthrough (ADR-004)."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from app.adapters.storage.local_fs import LocalFSBackend
from app.modules.documents.ports.storage import (
    StorageError,
    StorageObjectNotFoundError,
    StoragePayloadTooLargeError,
    StoredObjectMeta,
)


class S3CompatibleBackend:
    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None,
        region_name: str,
        access_key: str,
        secret_key: str,
        max_pool_connections: int = 16,
    ) -> None:
        self._bucket = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region_name,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=BotoConfig(
                signature_version="s3v4",
                connect_timeout=5,
                read_timeout=30,
                retries={"max_attempts": 2, "mode": "standard"},
                max_pool_connections=max_pool_connections,
            ),
        )

    def put_stream(
        self,
        key: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
    ) -> StoredObjectMeta:
        hasher = hashlib.sha256()
        total = 0
        with tempfile.NamedTemporaryFile(prefix="sp-s3-", suffix=".tmp", delete=True) as tmp:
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
            tmp.seek(0)
            try:
                self._client.upload_fileobj(tmp, self._bucket, key)
            except ClientError as exc:
                raise StorageError(f"S3 upload failed: {exc}") from exc
        return StoredObjectMeta(key=key, byte_size=total, sha256_hex=hasher.hexdigest())

    def put_stream_exclusive(
        self,
        key: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
    ) -> StoredObjectMeta:
        """Create-only immutable S3 publish using If-None-Match: * with identical-hash replay check."""
        payload = stream.read(max_bytes + 1)
        if len(payload) > max_bytes:
            raise StoragePayloadTooLargeError(
                f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes"
            )
        digest = hashlib.sha256(payload).hexdigest()
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=payload,
                IfNoneMatch="*",
            )
            return StoredObjectMeta(key=key, byte_size=len(payload), sha256_hex=digest)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("PreconditionFailed", "412") or status == 412:
                existing = self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()
                existing_sha = hashlib.sha256(existing).hexdigest()
                if existing_sha != digest:
                    raise StorageError(
                        f"Immutable S3 key conflict for {key}: existing hash {existing_sha} != {digest}"
                    ) from exc
                return StoredObjectMeta(key=key, byte_size=len(existing), sha256_hex=existing_sha)
            raise StorageError(f"S3 exclusive put failed: {exc}") from exc

    def stat(self, key: str) -> int:
        try:
            resp = self._client.head_object(Bucket=self._bucket, Key=key)
            return int(resp["ContentLength"])
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                raise StorageObjectNotFoundError(key) from exc
            raise StorageError(f"S3 head_object failed: {exc}") from exc

    def open_range_stream(
        self,
        key: str,
        *,
        start: int,
        end: int,
        chunk_size: int = 65536,
    ) -> Iterator[bytes]:
        try:
            resp = self._client.get_object(
                Bucket=self._bucket,
                Key=key,
                Range=f"bytes={start}-{end}",
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                raise StorageObjectNotFoundError(key) from exc
            raise StorageError(f"S3 get_object failed: {exc}") from exc

        body = resp["Body"]

        def _gen() -> Iterator[bytes]:
            try:
                while True:
                    chunk = body.read(chunk_size)
                    if not chunk:
                        break
                    yield chunk
            finally:
                body.close()

        return _gen()

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            raise StorageError(f"S3 delete failed: {exc}") from exc

    def health_check(self) -> bool:
        try:
            self._client.head_bucket(Bucket=self._bucket)
            return True
        except ClientError:
            return False


def build_storage_backend(settings) -> LocalFSBackend | S3CompatibleBackend:
    if settings.storage_backend == "s3":
        return S3CompatibleBackend(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
        )
    root = Path(settings.storage_local_path)
    return LocalFSBackend(root)
