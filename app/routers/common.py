from collections.abc import Sequence
from typing import Any

from fastapi import Depends, Query
from pydantic import BaseModel

from app.auth import get_current_merchant
from app.scenarios import apply_scenario
from app.schemas import ErrorResponse

# Every merchant-facing router shares these: API key auth + rate limit, then fault-injection scenarios.
merchant_dependencies = [Depends(get_current_merchant), Depends(apply_scenario)]

# SQLite and PostgreSQL both take a signed 64-bit offset; anything near that is a client bug, not a page.
MAX_OFFSET = 2**31 - 1


def error_responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    """Documents the error envelope for the given status codes, so the OpenAPI document matches what the API
    sends (FastAPI's default 422 shape is not ours) and conformance fuzzers can check every response."""
    descriptions = {
        400: "Malformed request",
        401: "Missing or invalid API key",
        404: "The object does not exist or belongs to another merchant",
        409: "Conflict with the current state (duplicate, idempotency key reuse)",
        413: "Request body too large",
        422: "Validation or business-rule failure",
        429: "Rate limit or authentication-failure throttle exceeded",
        500: "Forced through X-Sandbox-Scenario: server_error",
    }
    return {code: {"model": ErrorResponse, "description": descriptions[code]} for code in codes}


MERCHANT_ERRORS = error_responses(400, 401, 404, 409, 413, 422, 429, 500)
ADMIN_ERRORS = error_responses(400, 401, 404, 409, 413, 422, 429)


class Pagination:
    def __init__(
        self,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0, le=MAX_OFFSET),
    ):
        self.limit = limit
        self.offset = offset


def envelope(model: type[BaseModel], obj: Any) -> dict[str, Any]:
    return {"data": model.model_validate(obj).model_dump(mode="json")}


def page(model: type[BaseModel], items: Sequence[Any], total: int, pagination: Pagination) -> dict[str, Any]:
    return {
        "data": [model.model_validate(i).model_dump(mode="json") for i in items],
        "meta": {
            "limit": pagination.limit,
            "offset": pagination.offset,
            "total": total,
            "has_more": pagination.offset + len(items) < total,
        },
    }
