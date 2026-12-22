"""Webhook signing. Shared by the sandbox (signing) and any consumer (verification).

Header format (Stripe-style):  X-Sandbox-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>
Signed payload:                 f"{timestamp}.{raw_body}"
"""

import hashlib
import hmac
import time

HEADER = "X-Sandbox-Signature"


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


def parse(header: str) -> tuple[int, str]:
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    return int(parts["t"]), parts["v1"]


def verify(
    secret: str, header: str, body: bytes, tolerance_seconds: int = 300, now: int | None = None
) -> bool:
    try:
        timestamp, provided = parse(header)
    except (KeyError, ValueError):
        return False
    current = now if now is not None else int(time.time())
    if abs(current - timestamp) > tolerance_seconds:
        return False
    expected = sign(secret, timestamp, body).split("v1=")[1]
    return hmac.compare_digest(expected, provided)
