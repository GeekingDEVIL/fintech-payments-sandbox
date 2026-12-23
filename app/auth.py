import hashlib
import hmac
import threading
import time
from collections import defaultdict, deque

from fastapi import Depends, Request, Security
from fastapi.security import APIKeyHeader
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
auth_failures = RateLimiter()

# Declared as OpenAPI security schemes (not plain headers) so the spec says which operations need which key,
# the docs get an Authorize button, and scanners can test authentication from the spec alone.
merchant_key_scheme = APIKeyHeader(name="X-API-Key", scheme_name="MerchantApiKey", auto_error=False)
admin_key_scheme = APIKeyHeader(name="X-Admin-Key", scheme_name="AdminApiKey", auto_error=False)


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def record_auth_failure(request: Request, settings: Settings) -> None:
    """Count a failed authentication against the caller's address; past the limit, answer 429 instead of 401
    so a wrong key cannot be tried thousands of times a minute."""
    allowed, _ = auth_failures.check(client_address(request), settings.auth_failures_per_minute)
    if not allowed:
        raise ApiError(
            429,
            "too_many_auth_failures",
            "Too many failed authentication attempts; retry after a minute",
            {"retry_after_seconds": 60},
        )


def require_admin(
    request: Request,
    x_admin_key: str | None = Security(admin_key_scheme),
    settings: Settings = Depends(get_settings),
) -> None:
    # Constant-time comparison: a plain != leaks how many leading bytes matched through response timing.
    if not x_admin_key or not hmac.compare_digest(x_admin_key.encode(), settings.admin_api_key.encode()):
        record_auth_failure(request, settings)
        raise Unauthorized("A valid admin key is required (X-Admin-Key)")


def get_current_merchant(
    request: Request,
    x_api_key: str | None = Security(merchant_key_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Merchant:
    if not x_api_key:
        raise Unauthorized("Missing X-API-Key header")
    merchant = db.scalar(select(Merchant).where(Merchant.api_key_hash == hash_key(x_api_key)))
    if merchant is None:
        record_auth_failure(request, settings)
        raise Unauthorized("Invalid API key")

    allowed, remaining = rate_limiter.check(merchant.id, settings.rate_limit_per_minute)
    request.state.rate_limit = (settings.rate_limit_per_minute, remaining)
    if not allowed:
        raise ApiError(
            429, "rate_limited", "Too many requests; retry after a minute", {"retry_after_seconds": 60}
        )
    return merchant
