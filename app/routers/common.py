from collections.abc import Sequence
from typing import Any

from fastapi import Depends, Query
from pydantic import BaseModel

from app.auth import get_current_merchant
from app.scenarios import apply_scenario

# Every merchant-facing router shares these: API key auth + rate limit, then fault-injection scenarios.
merchant_dependencies = [Depends(get_current_merchant), Depends(apply_scenario)]


class Pagination:
    def __init__(self, limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0)):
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
