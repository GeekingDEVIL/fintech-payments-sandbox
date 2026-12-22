import hashlib
import json
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.ids import new_id
from app.models import IdempotencyRecord

HEADER = "Idempotency-Key"


def _hash_body(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


class IdempotencyGuard:
    """Makes a POST safe to retry.

    `begin()` reserves the key by inserting a record before any work happens; the unique constraint on
    (merchant_id, key) is what serialises concurrent requests, so this holds across processes. A second
    request with the same key gets the stored response once the first completes, a 409 while it is still
    in flight, or a 422 if its body differs. A handler that fails calls `abandon()` so errors are never
    memoised and the client can retry with the same key.
    """

    def __init__(self, db: Session, merchant_id: str, request: Request, body: dict[str, Any], required: bool):
        self.db = db
        self.merchant_id = merchant_id
        self.key = request.headers.get(HEADER)
        self.method = request.method
        self.path = request.url.path
        self.request_hash = _hash_body(body)
        self.record: IdempotencyRecord | None = None
        if required and not self.key:
            raise ApiError(
                400, "idempotency_key_required", f"The {HEADER} header is required for this endpoint"
            )
        if self.key and len(self.key) > 120:
            raise ApiError(400, "idempotency_key_invalid", f"{HEADER} must be at most 120 characters")

    def begin(self) -> JSONResponse | None:
        """Reserve the key. Returns a replayed response if this key already completed."""
        if not self.key:
            return None
        record = IdempotencyRecord(
            id=new_id("idem"),
            merchant_id=self.merchant_id,
            key=self.key,
            method=self.method,
            path=self.path,
            request_hash=self.request_hash,
        )
        self.db.add(record)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            return self._existing()
        self.record = record
        return None

    def _existing(self) -> JSONResponse:
        existing = self.db.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.merchant_id == self.merchant_id, IdempotencyRecord.key == self.key
            )
        )
        assert existing is not None
        if existing.request_hash != self.request_hash or existing.path != self.path:
            raise ApiError(
                422,
                "idempotency_key_reused",
                f"{HEADER} '{self.key}' was already used with a different request",
                {"original_path": existing.path, "original_created_at": existing.created_at.isoformat()},
            )
        if existing.response_status is None:
            raise ApiError(
                409,
                "idempotency_key_in_progress",
                f"A request with {HEADER} '{self.key}' is still being processed; retry shortly",
                {"retry_after_seconds": 1},
            )
        return JSONResponse(
            status_code=existing.response_status,
            content=existing.response_body,
            headers={"Idempotent-Replayed": "true"},
        )

    def save(self, status_code: int, body: dict[str, Any]) -> None:
        if self.record is None:
            return
        self.record.response_status = status_code
        self.record.response_body = body
        self.db.commit()

    def abandon(self) -> None:
        """Release the key after a failed attempt so the client can retry."""
        if self.record is None:
            return
        self.db.rollback()
        self.db.delete(self.record)
        self.db.commit()
        self.record = None
