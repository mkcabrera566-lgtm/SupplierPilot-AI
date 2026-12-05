from http import HTTPStatus
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class ProblemHTTPException(HTTPException):
    def __init__(self, status_code: int, detail: str, *, code: str):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


def install_error_handlers(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_id(request: Request, call_next):
        request.state.request_id = str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    def problem(request: Request, status: int, title: str, detail: str, code: str) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None) or str(uuid4())
        return JSONResponse(
            status_code=status,
            media_type="application/problem+json",
            content={
                "type": "about:blank",
                "title": title,
                "status": status,
                "detail": detail,
                "instance": request.url.path,
                "code": code,
                "request_id": req_id,
            },
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        try:
            title = HTTPStatus(exc.status_code).phrase
        except ValueError:
            title = "HTTP Error"
        code = exc.code if isinstance(exc, ProblemHTTPException) else f"HTTP_{exc.status_code}"
        response = problem(request, exc.status_code, title, str(exc.detail), code)
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return problem(
            request,
            422,
            "Unprocessable Content",
            "Request validation failed",
            "REQUEST_VALIDATION_FAILED",
        )
