"""ASGI pre-multipart body size guard (prevents unbounded disk spill before UploadFile parsing)."""

from __future__ import annotations

import json
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send


class _BodyLimitExceeded(Exception):
    pass


class RequestBodyLimitMiddleware:
    """Enforces actual streamed request body byte limit BEFORE multipart parsing."""

    def __init__(self, app: ASGIApp, *, multipart_overhead_bytes: int = 2 * 1024 * 1024) -> None:
        self.app = app
        self._overhead = multipart_overhead_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        app_state = scope.get("app").state if scope.get("app") is not None else None
        settings = getattr(app_state, "settings", None)
        max_mb = int(getattr(settings, "max_upload_size_mb", 50))
        limit = max_mb * 1024 * 1024 + self._overhead
        received = 0

        async def _bounded_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                received += len(body)
                if received > limit:
                    raise _BodyLimitExceeded()
            return message

        try:
            await self.app(scope, _bounded_receive, send)
        except _BodyLimitExceeded:
            req_id = str(uuid4())
            payload = json.dumps(
                {
                    "type": "about:blank",
                    "title": "Content Too Large",
                    "status": 413,
                    "detail": f"Request body exceeds limit of {max_mb} MB",
                    "instance": scope.get("path", "/"),
                    "code": "HTTP_413",
                    "request_id": req_id,
                }
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 413,
                    "headers": [
                        (b"content-type", b"application/problem+json"),
                        (b"content-length", str(len(payload)).encode("ascii")),
                        (b"x-request-id", req_id.encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": payload})
