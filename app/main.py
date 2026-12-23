import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app import __version__
from app.config import get_settings
from app.database import init_db
from app.errors import register_exception_handlers
from app.routers import admin, deposits, health, payouts, simulate, transactions, wallets, webhooks
from app.scenarios import MalformedJsonScenario

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

# A client-supplied request id is echoed in a header and logged: only a bounded, plain token is accepted.
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

DESCRIPTION = """
A self-contained **payments platform** built to be tested: merchants, multi-currency wallets, deposits,
payouts to crypto addresses or IBAN/BIC bank accounts, an immutable ledger, **HMAC-signed webhooks with
retries**, **idempotency keys**, rate limiting and **fault injection**.

Authenticate with `X-API-Key` (merchant) or `X-Admin-Key` (admin). Every error has the shape
`{"error": {"code", "message", "details"}}`.
"""


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    if get_settings().seed_demo_data:
        from app.seed import seed

        seed()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        openapi_tags=[
            {"name": "health"},
            {"name": "admin", "description": "Merchant provisioning (X-Admin-Key)"},
            {"name": "merchants"},
            {"name": "wallets"},
            {"name": "deposits"},
            {"name": "payouts"},
            {"name": "transactions", "description": "Ledger and reports"},
            {"name": "webhooks", "description": "Endpoints, events, deliveries, retries"},
            {"name": "simulate", "description": "Stand-ins for the outside world (sandbox only)"},
        ],
    )
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        supplied = request.headers.get("X-Request-Id", "")
        request.state.request_id = (
            supplied if REQUEST_ID_PATTERN.match(supplied) else f"req_{uuid.uuid4().hex[:16]}"
        )
        response: Response
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > settings.max_body_bytes:
            response = JSONResponse(
                status_code=413,
                content={
                    "error": {
                        "code": "payload_too_large",
                        "message": f"Request body exceeds {settings.max_body_bytes} bytes",
                        "request_id": request.state.request_id,
                    }
                },
            )
        else:
            try:
                response = await call_next(request)
            except MalformedJsonScenario:
                response = PlainTextResponse(
                    "{not: valid json", status_code=200, media_type="application/json"
                )
        response.headers["X-Request-Id"] = request.state.request_id
        # API responses are never cacheable, never sniffed and never framed. The interactive docs keep their
        # own scripts, so the CSP is applied to everything except them.
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith(("/docs", "/redoc")):
            response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        rate = getattr(request.state, "rate_limit", None)
        if rate:
            response.headers["X-RateLimit-Limit"] = str(rate[0])
            response.headers["X-RateLimit-Remaining"] = str(rate[1])
        return response

    register_exception_handlers(app)
    for router in (health, admin, wallets, deposits, payouts, transactions, webhooks, simulate):
        app.include_router(router.router)

    original_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        # The idempotency guard, not FastAPI, validates the header (presence on payouts, 1..120 characters),
        # so the 400s keep their contract codes; the document still has to state those rules.
        if app.openapi_schema is None:
            schema = original_openapi()
            for path, required in (("/v1/payouts", True), ("/v1/deposits", False)):
                for parameter in schema["paths"][path]["post"]["parameters"]:
                    if parameter["name"] == "Idempotency-Key":
                        parameter["required"] = required
                        parameter["schema"] = {"type": "string", "minLength": 1, "maxLength": 120}
        return app.openapi_schema or {}

    app.openapi = openapi  # type: ignore[method-assign]
    return app


app = create_app()
