from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    """Every non-2xx response has the same shape: {"error": {"code", "message", "details"}}."""

    def __init__(self, status_code: int, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details

    def to_response(self, request_id: str | None = None) -> JSONResponse:
        body: dict[str, Any] = {"error": {"code": self.code, "message": self.message}}
        if self.details is not None:
            body["error"]["details"] = self.details
        if request_id:
            body["error"]["request_id"] = request_id
        return JSONResponse(status_code=self.status_code, content=body)


class NotFound(ApiError):
    def __init__(self, resource: str, identifier: str):
        super().__init__(404, "not_found", f"{resource} '{identifier}' was not found")


class Unauthorized(ApiError):
    def __init__(self, message: str = "A valid API key is required"):
        super().__init__(401, "unauthorized", message)


class Forbidden(ApiError):
    def __init__(self, message: str = "You do not have access to this resource"):
        super().__init__(403, "forbidden", message)


class Conflict(ApiError):
    def __init__(self, code: str, message: str, details: Any = None):
        super().__init__(409, code, message, details)


class UnprocessableEntity(ApiError):
    def __init__(self, code: str, message: str, details: Any = None):
        super().__init__(422, code, message, details)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return exc.to_response(getattr(request.state, "request_id", None))

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Framework-raised errors (unknown route, wrong method, unparsable body) use our envelope too.
        codes = {400: "bad_request", 404: "not_found", 405: "method_not_allowed", 413: "payload_too_large"}
        code = codes.get(exc.status_code, "http_error")
        response = ApiError(exc.status_code, code, str(exc.detail)).to_response(
            getattr(request.state, "request_id", None)
        )
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {"field": ".".join(str(p) for p in e.get("loc", []) if p != "body"), "message": e.get("msg")}
            for e in exc.errors()
        ]
        return ApiError(422, "validation_error", "Request validation failed", details).to_response(
            getattr(request.state, "request_id", None)
        )
