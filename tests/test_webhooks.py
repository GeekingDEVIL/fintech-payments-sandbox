import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app import signature
from tests.conftest import ETH_ADDRESS, MerchantContext

HOOK_URL = "https://merchant.example/hooks"


def register(client: TestClient, merchant: MerchantContext, events: list[str] | None = None) -> dict:
    r = client.post(
        "/v1/webhooks",
        json={"url": HOOK_URL, "events": events or ["*"], "description": "primary"},
        headers=merchant.headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


def test_register_returns_secret_once(client: TestClient, merchant: MerchantContext) -> None:
    endpoint = register(client, merchant)
    assert endpoint["secret"].startswith("whsec_")
    listed = client.get("/v1/webhooks", headers=merchant.headers).json()["data"][0]
    assert "secret" not in listed and listed["url"] == HOOK_URL
    r = client.post(
        "/v1/webhooks", json={"url": HOOK_URL, "events": ["nope.event"]}, headers=merchant.headers
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_event_type"
    assert (
        "deposit.confirmed" in client.get("/v1/webhook-event-types", headers=merchant.headers).json()["data"]
    )


@respx.mock
def test_deposit_confirmation_delivers_signed_webhook(client: TestClient, merchant: MerchantContext) -> None:
    endpoint = register(client, merchant, ["deposit.confirmed"])
    route = respx.post(HOOK_URL).mock(return_value=httpx.Response(200, text="ok"))
    wallet = merchant.create_wallet("USDT")
    deposit = merchant.fund_wallet(wallet["id"], "42")  # create (not subscribed) + confirm (subscribed)

    assert route.call_count == 1
    request = route.calls.last.request
    body = json.loads(request.content)
    assert body["type"] == "deposit.confirmed"
    assert body["data"]["id"] == deposit["id"] and body["data"]["amount"] == "42"
    assert request.headers["X-Sandbox-Event-Type"] == "deposit.confirmed"
    assert request.headers["X-Sandbox-Attempt"] == "1"
    assert signature.verify(endpoint["secret"], request.headers[signature.HEADER], request.content)
    assert not signature.verify("whsec_wrong", request.headers[signature.HEADER], request.content)

    deliveries = client.get(f"/v1/webhooks/{endpoint['id']}/deliveries", headers=merchant.headers).json()[
        "data"
    ]
    assert len(deliveries) == 1
    assert deliveries[0]["status"] == "success" and deliveries[0]["response_status"] == 200
    assert deliveries[0]["response_body"] == "ok"
    events = client.get("/v1/webhook-events", headers=merchant.headers).json()["data"]
    assert [e["type"] for e in events] == ["deposit.confirmed", "deposit.created"]


@respx.mock
def test_failed_delivery_is_retried_until_success(client: TestClient, merchant: MerchantContext) -> None:
    endpoint = register(client, merchant, ["payout.created"])
    route = respx.post(HOOK_URL).mock(
        side_effect=[httpx.Response(500), httpx.ConnectError("boom"), httpx.Response(200)]
    )
    wallet = merchant.create_wallet("USDT")
    merchant.fund_wallet(wallet["id"], "10")
    r = client.post(
        "/v1/payouts",
        json={
            "wallet_id": wallet["id"],
            "amount": "1",
            "destination": {"type": "crypto", "address": ETH_ADDRESS},
        },
        headers={**merchant.headers, "Idempotency-Key": "k"},
    )
    assert r.status_code == 201
    assert route.call_count == 3  # 1 attempt + 2 retries from the "0,0" schedule
    deliveries = client.get(f"/v1/webhooks/{endpoint['id']}/deliveries", headers=merchant.headers).json()[
        "data"
    ]
    by_attempt = {d["attempt"]: d for d in deliveries}
    assert by_attempt[1]["status"] == "failed" and by_attempt[1]["response_status"] == 500
    assert by_attempt[2]["status"] == "failed" and "ConnectError" in by_attempt[2]["error"]
    assert by_attempt[3]["status"] == "success"


@respx.mock
def test_gives_up_after_schedule_and_manual_retry_works(
    client: TestClient, merchant: MerchantContext
) -> None:
    endpoint = register(client, merchant, ["webhook.test"])
    route = respx.post(HOOK_URL).mock(return_value=httpx.Response(503))
    r = client.post(f"/v1/webhooks/{endpoint['id']}/test", headers=merchant.headers)
    assert r.status_code == 202 and r.json()["data"]["type"] == "webhook.test"
    assert route.call_count == 3
    deliveries = client.get(f"/v1/webhooks/{endpoint['id']}/deliveries", headers=merchant.headers).json()[
        "data"
    ]
    assert all(d["status"] == "failed" for d in deliveries) and len(deliveries) == 3

    route.mock(return_value=httpx.Response(200))
    r = client.post(f"/v1/webhook-deliveries/{deliveries[0]['id']}/retry", headers=merchant.headers)
    assert r.status_code == 202
    assert r.json()["data"]["attempt"] == 4
    assert route.call_count == 4
    latest = client.get(f"/v1/webhooks/{endpoint['id']}/deliveries", headers=merchant.headers).json()["data"][
        0
    ]
    assert latest["status"] == "success" and latest["attempt"] == 4


@respx.mock
def test_deleted_endpoint_and_unsubscribed_events_are_not_delivered(
    client: TestClient, merchant: MerchantContext
) -> None:
    only_payouts = register(client, merchant, ["payout.completed"])
    deleted = register(client, merchant, ["*"])
    assert client.delete(f"/v1/webhooks/{deleted['id']}", headers=merchant.headers).status_code == 204
    route = respx.post(HOOK_URL).mock(return_value=httpx.Response(200))
    wallet = merchant.create_wallet("USDT")
    merchant.fund_wallet(wallet["id"], "5")
    assert route.call_count == 0
    assert (
        client.get(f"/v1/webhooks/{only_payouts['id']}/deliveries", headers=merchant.headers).json()["meta"][
            "total"
        ]
        == 0
    )
    assert client.get("/v1/webhooks", headers=merchant.headers).json()["data"][1]["active"] is False


@pytest.mark.parametrize("tolerance", [300])
def test_signature_rejects_stale_timestamp(tolerance: int) -> None:
    body = b'{"id":"evt_1"}'
    header = signature.sign("whsec_abc", 1_000_000, body)
    assert signature.verify("whsec_abc", header, body, tolerance, now=1_000_100)
    assert not signature.verify("whsec_abc", header, body, tolerance, now=1_000_000 + tolerance + 1)
    assert not signature.verify("whsec_abc", "garbage", body)
