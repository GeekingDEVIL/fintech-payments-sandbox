import hashlib
import threading
import time
from collections import defaultdict, deque

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.errors import ApiError, Unauthorized
from app.models import Merchant


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class RateLimiter:
    """Fixed one-minute sliding window per merchant, in memory. Enough for a sandbox; a real system
    would use Redis so limits hold across instances."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= limit:
                return False, 0
            q.append(now)
            return True, limit - len(q)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = RateLimiter()


def require_admin(
    x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    settings: Settings = Depends(get_settings),
) -> None:
    if not x_admin_key or x_admin_key != settings.admin_api_key:
        raise Unauthorized("A valid admin key is required (X-Admin-Key)")


def get_current_merchant(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Merchant:
    if not x_api_key:
        raise Unauthorized("Missing X-API-Key header")
    merchant = db.scalar(select(Merchant).where(Merchant.api_key_hash == hash_key(x_api_key)))
    if merchant is None:
        raise Unauthorized("Invalid API key")

    allowed, remaining = rate_limiter.check(merchant.id, settings.rate_limit_per_minute)
    request.state.rate_limit = (settings.rate_limit_per_minute, remaining)
    if not allowed:
        raise ApiError(
            429, "rate_limited", "Too many requests; retry after a minute", {"retry_after_seconds": 60}
        )
    return merchant
