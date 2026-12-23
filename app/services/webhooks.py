"""Webhook fan-out with signed deliveries and retries.

Delivery runs as a FastAPI background task after the triggering response is sent. Each attempt is
recorded as a WebhookDelivery row so the merchant can inspect what was sent, when, and what came back.
"""

import asyncio
import ipaddress
import json
import logging
import socket
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import signature
from app.config import get_settings
from app.database import SessionLocal
from app.errors import NotFound
from app.ids import new_id
from app.models import Merchant, WebhookDelivery, WebhookEndpoint, WebhookEvent, utcnow

log = logging.getLogger("sandbox.webhooks")

EVENT_TYPES = (
    "deposit.created",
    "deposit.confirmed",
    "deposit.failed",
    "payout.created",
    "payout.completed",
    "payout.failed",
    "payout.cancelled",
    "webhook.test",
)


def get_endpoint(db: Session, merchant: Merchant, endpoint_id: str) -> WebhookEndpoint:
    endpoint = db.scalar(
        select(WebhookEndpoint).where(
            WebhookEndpoint.id == endpoint_id, WebhookEndpoint.merchant_id == merchant.id
        )
    )
    if endpoint is None:
        raise NotFound("webhook endpoint", endpoint_id)
    return endpoint


def _subscribed(endpoint: WebhookEndpoint, event_type: str) -> bool:
    return endpoint.active and ("*" in endpoint.events or event_type in endpoint.events)


def emit(
    db: Session, merchant_id: str, event_type: str, data: dict[str, Any], background: BackgroundTasks
) -> WebhookEvent:
    event = WebhookEvent(id=new_id("evt"), merchant_id=merchant_id, type=event_type, payload=data)
    db.add(event)
    # The deliveries reference the event by foreign key and nothing else ties the two mappers together, so
    # the unit of work may insert them in either order. Flush the parent row first; PostgreSQL enforces it.
    db.flush()
    endpoints = db.scalars(select(WebhookEndpoint).where(WebhookEndpoint.merchant_id == merchant_id)).all()
    deliveries = []
    for endpoint in endpoints:
        if _subscribed(endpoint, event_type):
            delivery = WebhookDelivery(
                id=new_id("whd"), endpoint_id=endpoint.id, event_id=event.id, attempt=1
            )
            db.add(delivery)
            deliveries.append(delivery.id)
    db.commit()
    for delivery_id in deliveries:
        background.add_task(deliver_with_retries, delivery_id)
    return event


def build_body(event: WebhookEvent) -> bytes:
    body = {
        "id": event.id,
        "type": event.type,
        "created_at": event.created_at.isoformat() + "Z",
        "data": event.payload,
    }
    return json.dumps(body, separators=(",", ":"), sort_keys=True).encode()


async def attempt(delivery_id: str) -> bool:
    """One HTTP attempt. Returns True on a 2xx response."""
    settings = get_settings()
    db = SessionLocal()
    try:
        delivery = db.get(WebhookDelivery, delivery_id)
        if delivery is None:
            return False
        endpoint = db.get(WebhookEndpoint, delivery.endpoint_id)
        event = db.get(WebhookEvent, delivery.event_id)
        if endpoint is None or event is None:
            return False
        body = build_body(event)
        timestamp = int(time.time())
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "fintech-payments-sandbox/1.0",
            signature.HEADER: signature.sign(endpoint.secret, timestamp, body),
            "X-Sandbox-Event-Id": event.id,
            "X-Sandbox-Event-Type": event.type,
            "X-Sandbox-Delivery-Id": delivery.id,
            "X-Sandbox-Attempt": str(delivery.attempt),
        }
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=settings.webhook_timeout_seconds) as client:
                response = await client.post(endpoint.url, content=body, headers=headers)
            delivery.response_status = response.status_code
            delivery.response_body = response.text[:2000]
            delivery.status = "success" if 200 <= response.status_code < 300 else "failed"
            if delivery.status == "failed":
                delivery.error = f"Non-2xx response: HTTP {response.status_code}"
        except httpx.HTTPError as exc:
            delivery.status = "failed"
            delivery.error = f"{type(exc).__name__}: {exc}"[:300]
        delivery.duration_ms = int((time.perf_counter() - started) * 1000)
        delivery.delivered_at = utcnow()
        db.commit()
        log.info("webhook %s attempt %s -> %s", delivery.id, delivery.attempt, delivery.status)
        return delivery.status == "success"
    finally:
        db.close()


async def deliver_with_retries(delivery_id: str) -> None:
    """First attempt now, then one new delivery row per retry following the configured schedule."""
    if await attempt(delivery_id):
        return
    current_id: str | None = delivery_id
    for delay in get_settings().retry_delays:
        await asyncio.sleep(delay)
        current_id = _next_attempt(current_id) if current_id else None
        if current_id is None or await attempt(current_id):
            return


def _next_attempt(previous_id: str) -> str | None:
    db = SessionLocal()
    try:
        previous = db.get(WebhookDelivery, previous_id)
        if previous is None:
            return None
        retry = WebhookDelivery(
            id=new_id("whd"),
            endpoint_id=previous.endpoint_id,
            event_id=previous.event_id,
            attempt=previous.attempt + 1,
        )
        db.add(retry)
        db.commit()
        return retry.id
    finally:
        db.close()


def manual_retry(db: Session, delivery: WebhookDelivery, background: BackgroundTasks) -> WebhookDelivery:
    retry = WebhookDelivery(
        id=new_id("whd"),
        endpoint_id=delivery.endpoint_id,
        event_id=delivery.event_id,
        attempt=delivery.attempt + 1,
    )
    db.add(retry)
    db.commit()
    background.add_task(attempt, retry.id)
    return retry


# ---------- destination URL policy ----------

BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal", "metadata"}


def _is_private_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (
            isinstance(ip, ipaddress.IPv6Address)
            and ip.ipv4_mapped is not None
            and _is_private_address(ip.ipv4_mapped)
        )
    )


def webhook_url_problem(url: str, allow_private: bool) -> str | None:
    """Why a webhook destination is not allowed, or None. Webhooks are server-side requests to a URL the
    merchant chose, so without this check a merchant could make the platform call its own metadata service,
    loopback admin ports or anything else on the internal network (SSRF)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "URL must be http(s) with a host"
    try:
        port = parsed.port
    except ValueError:
        return "URL port is out of range"
    if parsed.username or parsed.password:
        return "URL must not embed credentials"
    if allow_private:
        return None
    host = parsed.hostname.lower().rstrip(".")
    if host in BLOCKED_HOSTNAMES or host.endswith(".localhost") or host.endswith(".internal"):
        return f"host '{host}' is not a public address"
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        return f"host '{host}' is not a public address" if _is_private_address(literal) else None
    try:
        resolved = {info[4][0] for info in socket.getaddrinfo(host, port or 443, proto=socket.IPPROTO_TCP)}
    except (socket.gaierror, UnicodeError):  # UnicodeError: a label the IDNA codec cannot encode
        return f"host '{host}' does not resolve"
    for address in resolved:
        if _is_private_address(ipaddress.ip_address(address)):
            return f"host '{host}' resolves to a non-public address"
    return None
