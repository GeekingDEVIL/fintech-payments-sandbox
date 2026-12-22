"""A tiny webhook consumer for local demos and tests.

    uvicorn tools.webhook_receiver:app --port 9000

POST /webhooks            receives deliveries, verifies the signature when RECEIVER_WEBHOOK_SECRET is set,
                          and returns 500 for the first RECEIVER_FAIL_FIRST_N attempts of each event
GET  /received            lists everything received (newest first)
DELETE /received          clears the list
"""

import os
from collections import Counter
from typing import Any

from fastapi import FastAPI, Request, Response

from app import signature

app = FastAPI(title="Webhook receiver", version="1.0.0")
received: list[dict[str, Any]] = []
attempts_per_event: Counter[str] = Counter()


@app.post("/webhooks")
async def receive(request: Request) -> Response:
    body = await request.body()
    secret = os.getenv("RECEIVER_WEBHOOK_SECRET", "")
    header = request.headers.get(signature.HEADER, "")
    verified: bool | None = signature.verify(secret, header, body) if secret else None
    event_id = request.headers.get("X-Sandbox-Event-Id", "unknown")
    attempts_per_event[event_id] += 1
    fail_first_n = int(os.getenv("RECEIVER_FAIL_FIRST_N", "0"))
    status = 500 if attempts_per_event[event_id] <= fail_first_n else 200
    received.insert(
        0,
        {
            "event_id": event_id,
            "event_type": request.headers.get("X-Sandbox-Event-Type"),
            "delivery_id": request.headers.get("X-Sandbox-Delivery-Id"),
            "attempt": request.headers.get("X-Sandbox-Attempt"),
            "signature_verified": verified,
            "responded_with": status,
            "body": body.decode(),
        },
    )
    if secret and not verified:
        return Response(status_code=400, content="invalid signature")
    return Response(status_code=status, content="ok" if status == 200 else "simulated failure")


@app.get("/received")
def list_received() -> dict[str, Any]:
    return {"count": len(received), "data": received}


@app.delete("/received", status_code=204)
def clear() -> None:
    received.clear()
    attempts_per_event.clear()
