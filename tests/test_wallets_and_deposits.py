from decimal import Decimal

from fastapi.testclient import TestClient

from tests.conftest import MerchantContext


def test_create_wallet_per_currency(client: TestClient, merchant: MerchantContext) -> None:
    wallet = merchant.create_wallet("usdt")
    assert wallet["currency"] == "USDT"
    assert wallet["available_balance"] == "0"
    dup = client.post("/v1/wallets", json={"currency": "USDT"}, headers=merchant.headers)
    assert dup.status_code == 409
    assert dup.json()["error"]["details"]["wallet_id"] == wallet["id"]


def test_unsupported_currency_rejected(client: TestClient, merchant: MerchantContext) -> None:
    r = client.post("/v1/wallets", json={"currency": "DOGE"}, headers=merchant.headers)
    assert r.status_code == 422
    assert "unsupported currency" in r.json()["error"]["details"][0]["message"]


def test_list_wallets_is_paginated_and_scoped(client: TestClient, merchant: MerchantContext) -> None:
    for c in ("USDT", "EUR", "BTC"):
        merchant.create_wallet(c)
    r = client.get("/v1/wallets?limit=2", headers=merchant.headers)
    body = r.json()
    assert len(body["data"]) == 2
    assert body["meta"] == {"limit": 2, "offset": 0, "total": 3, "has_more": True}
    r = client.get("/v1/wallets?limit=2&offset=2", headers=merchant.headers)
    assert len(r.json()["data"]) == 1 and r.json()["meta"]["has_more"] is False


def test_wallet_of_another_merchant_is_not_found(client: TestClient, merchant: MerchantContext) -> None:
    other = client.post(
        "/v1/admin/merchants",
        json={"name": "Other", "email": "other@example.com"},
        headers={"X-Admin-Key": "test-admin-key"},
    ).json()["data"]
    wallet = merchant.create_wallet("EUR")
    r = client.get(f"/v1/wallets/{wallet['id']}", headers={"X-API-Key": other["api_key"]})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_deposit_lifecycle_credits_wallet_and_ledger(client: TestClient, merchant: MerchantContext) -> None:
    wallet = merchant.create_wallet("USDT")
    r = client.post(
        "/v1/deposits",
        json={"wallet_id": wallet["id"], "amount": "150.25", "reference": "INV-1", "metadata": {"order": 42}},
        headers=merchant.headers,
    )
    assert r.status_code == 201, r.text
    deposit = r.json()["data"]
    assert deposit["status"] == "pending"
    assert deposit["address"].startswith("0x")
    assert deposit["metadata"] == {"order": 42}
    assert merchant.balance(wallet["id"]) == (Decimal("0"), Decimal("0"))

    r = client.post(
        f"/v1/simulate/deposits/{deposit['id']}/confirm",
        json={"tx_hash": "0xabc", "confirmations": 6},
        headers=merchant.headers,
    )
    assert r.status_code == 200
    confirmed = r.json()["data"]
    assert (
        confirmed["status"] == "confirmed"
        and confirmed["tx_hash"] == "0xabc"
        and confirmed["confirmations"] == 6
    )
    assert merchant.balance(wallet["id"]) == (Decimal("150.25"), Decimal("0"))

    ledger = client.get("/v1/transactions", headers=merchant.headers).json()
    assert ledger["meta"]["total"] == 1
    entry = ledger["data"][0]
    assert entry["type"] == "deposit" and entry["amount"] == "150.25" and entry["balance_after"] == "150.25"
    assert entry["reference_id"] == deposit["id"]


def test_confirming_twice_never_double_credits(client: TestClient, merchant: MerchantContext) -> None:
    wallet = merchant.create_wallet("EUR")
    deposit = merchant.fund_wallet(wallet["id"], "100")
    r = client.post(f"/v1/simulate/deposits/{deposit['id']}/confirm", json={}, headers=merchant.headers)
    assert r.status_code == 200
    assert merchant.balance(wallet["id"])[0] == Decimal("100")
    assert client.get("/v1/transactions", headers=merchant.headers).json()["meta"]["total"] == 1


def test_failed_deposit_cannot_be_confirmed(client: TestClient, merchant: MerchantContext) -> None:
    wallet = merchant.create_wallet("BTC")
    deposit = client.post(
        "/v1/deposits", json={"wallet_id": wallet["id"], "amount": "0.5"}, headers=merchant.headers
    ).json()["data"]
    assert deposit["address"].startswith("bc1q")
    r = client.post(
        f"/v1/simulate/deposits/{deposit['id']}/fail", json={"reason": "reorg"}, headers=merchant.headers
    )
    assert r.json()["data"]["status"] == "failed" and r.json()["data"]["failure_reason"] == "reorg"
    r = client.post(f"/v1/simulate/deposits/{deposit['id']}/confirm", json={}, headers=merchant.headers)
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_state"
    assert merchant.balance(wallet["id"])[0] == Decimal("0")


def test_deposit_amount_must_be_positive(client: TestClient, merchant: MerchantContext) -> None:
    wallet = merchant.create_wallet("USDT")
    for amount in ("0", "-5", "abc"):
        r = client.post(
            "/v1/deposits", json={"wallet_id": wallet["id"], "amount": amount}, headers=merchant.headers
        )
        assert r.status_code == 422, amount


def test_deposit_list_filters(client: TestClient, merchant: MerchantContext) -> None:
    wallet = merchant.create_wallet("USDT")
    merchant.fund_wallet(wallet["id"], "10")
    client.post("/v1/deposits", json={"wallet_id": wallet["id"], "amount": "20"}, headers=merchant.headers)
    assert client.get("/v1/deposits", headers=merchant.headers).json()["meta"]["total"] == 2
    assert client.get("/v1/deposits?status=pending", headers=merchant.headers).json()["meta"]["total"] == 1
    assert (
        client.get("/v1/deposits?status=confirmed", headers=merchant.headers).json()["data"][0]["amount"]
        == "10"
    )
