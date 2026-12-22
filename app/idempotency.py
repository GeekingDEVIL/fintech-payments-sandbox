import hashlib
import json
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.ids import new_id
from app.models import IdempotencyRecord

HEADER = "Idempotency-Key"


def _hash_body(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


class IdempotencyGuard:
    """Replays the stored response for a repeated key; rejects a key reused with a different body."""

    def __init__(self, db: Session, merchant_id: str, request: Request, body: dict[str, Any], required: bool):
        self.db = db
        self.merchant_id = merchant_id
        self.key = request.headers.get(HEADER)
        self.method = request.method
        self.path = request.url.path
        self.request_hash = _hash_body(body)
        if required and not self.key:
            raise ApiError(
                400, "idempotency_key_required", f"The {HEADER} header is required for this endpoint"
            )
        if self.key and len(self.key) > 120:
            raise ApiError(400, "idempotency_key_invalid", f"{HEADER} must be at most 120 characters")

    def replay(self) -> JSONResponse | None:
        if not self.key:
            return None
        record = self.db.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.merchant_id == self.merchant_id, IdempotencyRecord.key == self.key
            )
        )
        if record is None:
            return None
        if record.request_hash != self.request_hash or record.path != self.path:
            raise ApiError(
                422,
                "idempotency_key_reused",
                f"{HEADER} '{self.key}' was already used with a different request",
                {"original_path": record.path, "original_created_at": record.created_at.isoformat()},
            )
        return JSONResponse(
            status_code=record.response_status,
            content=record.response_body,
            headers={"Idempotent-Replayed": "true"},
        )

    def save(self, status_code: int, body: dict[str, Any]) -> None:
        if not self.key:
            return
        self.db.add(
            IdempotencyRecord(
                id=new_id("idem"),
                merchant_id=self.merchant_id,
                key=self.key,
                method=self.method,
                path=self.path,
                request_hash=self.request_hash,
                response_status=status_code,
                response_body=body,
            )
        )
        self.db.commit()
