from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ETH_ADDRESS, VALID_BIC, VALID_IBAN, MerchantContext

BANK = {"type": "bank", "account_holder": "Jane Doe", "iban": VALID_IBAN, "bic": VALID_BIC}


def create_payout(
    client: TestClient,
    merchant: MerchantContext,
    wallet_id: str,
    amount: str,
    destination: dict,
    key: str = "key-1",
):
    return client.post(
        "/v1/payouts",
        json={"wallet_id": wallet_id, "amount": amount, "destination": destination, "reference": "PAY-1"},
        headers={**merchant.headers, "Idempotency-Key": key},
    )


def test_payout_reserves_funds_then_settles(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    wallet_id = funded_usdt_wallet["id"]
    r = create_payout(
        client, merchant, wallet_id, "200", {"type": "crypto", "address": ETH_ADDRESS, "network": "ERC20"}
    )
    assert r.status_code == 201, r.text
    payout = r.json()["data"]
    assert payout["status"] == "processing"
    assert payout["fee"] == "1"  # 0.5% of 200
    assert payout["destination"]["address"] == ETH_ADDRESS
    assert merchant.balance(wallet_id) == (Decimal("799"), Decimal("201"))

    r = client.post(
        f"/v1/simulate/payouts/{payout['id']}/complete",
        json={"tx_hash": "0xdeadbeef"},
        headers=merchant.headers,
    )
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "completed" and r.json()["data"]["tx_hash"] == "0xdeadbeef"
    assert merchant.balance(wallet_id) == (Decimal("799"), Decimal("0"))

    types = [e["type"] for e in client.get("/v1/transactions", headers=merchant.headers).json()["data"]]
    assert types == ["payout", "deposit"]


def test_failed_payout_returns_funds(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    wallet_id = funded_usdt_wallet["id"]
    payout = create_payout(
        client, merchant, wallet_id, "100", {"type": "crypto", "address": ETH_ADDRESS}
    ).json()["data"]
    r = client.post(
        f"/v1/simulate/payouts/{payout['id']}/fail",
        json={"reason": "network_congested"},
        headers=merchant.headers,
    )
    assert r.json()["data"]["status"] == "failed"
    assert r.json()["data"]["failure_reason"] == "network_congested"
    assert merchant.balance(wallet_id) == (Decimal("1000"), Decimal("0"))
    reversal = client.get("/v1/transactions?type=payout_reversal", headers=merchant.headers).json()["data"][0]
    assert reversal["amount"] == "100.5" and reversal["balance_after"] == "1000"


def test_cancel_processing_payout(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    payout = create_payout(
        client, merchant, funded_usdt_wallet["id"], "50", {"type": "crypto", "address": ETH_ADDRESS}
    ).json()["data"]
    r = client.post(f"/v1/payouts/{payout['id']}/cancel", headers=merchant.headers)
    assert r.json()["data"]["status"] == "cancelled"
    assert merchant.balance(funded_usdt_wallet["id"]) == (Decimal("1000"), Decimal("0"))
    again = client.post(f"/v1/payouts/{payout['id']}/cancel", headers=merchant.headers)
    assert again.status_code == 409


def test_insufficient_funds(client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict) -> None:
    r = create_payout(
        client, merchant, funded_usdt_wallet["id"], "1000", {"type": "crypto", "address": ETH_ADDRESS}
    )
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "insufficient_funds"
    assert err["details"] == {"available_balance": "1000.00000000", "required": "1005.00000000"}
    assert merchant.balance(funded_usdt_wallet["id"]) == (Decimal("1000"), Decimal("0"))


def test_bank_payout_from_fiat_wallet(client: TestClient, merchant: MerchantContext) -> None:
    wallet = merchant.create_wallet("EUR")
    merchant.fund_wallet(wallet["id"], "500")
    r = create_payout(client, merchant, wallet["id"], "100", BANK)
    assert r.status_code == 201, r.text
    dest = r.json()["data"]["destination"]
    assert dest == {
        "type": "bank",
        "account_holder": "Jane Doe",
        "iban": "GB82WEST12345698765432",
        "bic": "DEUTDEFF",
        "bank_country": "GB",
    }
    r = client.post(
        f"/v1/simulate/payouts/{r.json()['data']['id']}/complete", json={}, headers=merchant.headers
    )
    assert r.json()["data"]["status"] == "completed" and r.json()["data"]["tx_hash"] is None


@pytest.mark.parametrize(
    ("iban", "code"),
    [
        ("GB82 WEST 1234 5698 7654 33", "invalid_iban"),  # bad checksum
        ("GB82WEST123456987654", "invalid_iban"),  # wrong length for GB
        ("XX00INVALID000000", "invalid_iban"),
    ],
)
def test_invalid_iban_rejected(client: TestClient, merchant: MerchantContext, iban: str, code: str) -> None:
    wallet = merchant.create_wallet("EUR")
    merchant.fund_wallet(wallet["id"], "500")
    r = create_payout(client, merchant, wallet["id"], "10", {**BANK, "iban": iban})
    assert r.status_code == 422 and r.json()["error"]["code"] == code


@pytest.mark.parametrize("bic", ["DEUT", "DEUTDEFFXXXXX", "12345678", "DEUT1EFF"])
def test_invalid_bic_rejected(client: TestClient, merchant: MerchantContext, bic: str) -> None:
    wallet = merchant.create_wallet("EUR")
    merchant.fund_wallet(wallet["id"], "500")
    r = create_payout(client, merchant, wallet["id"], "10", {**BANK, "bic": bic})
    assert r.status_code == 422
    assert r.json()["error"]["code"] in {"invalid_bic", "validation_error"}


def test_valid_ibans_across_countries(client: TestClient, merchant: MerchantContext) -> None:
    wallet = merchant.create_wallet("EUR")
    merchant.fund_wallet(wallet["id"], "500")
    for i, iban in enumerate(
        ["DE89 3704 0044 0532 0130 00", "FR14 2004 1010 0505 0001 3M02 606", "NL91 ABNA 0417 1643 00"]
    ):
        r = create_payout(client, merchant, wallet["id"], "1", {**BANK, "iban": iban}, key=f"iban-{i}")
        assert r.status_code == 201, (iban, r.text)


def test_crypto_address_validation(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    r = create_payout(
        client,
        merchant,
        funded_usdt_wallet["id"],
        "1",
        {"type": "crypto", "address": "0x123456789012345678901234"},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_crypto_address"
    eur = merchant.create_wallet("EUR")
    merchant.fund_wallet(eur["id"], "10")
    r = create_payout(client, merchant, eur["id"], "1", {"type": "crypto", "address": ETH_ADDRESS})
    assert r.status_code == 422 and r.json()["error"]["code"] == "destination_currency_mismatch"


def test_payout_requires_idempotency_key(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    r = client.post(
        "/v1/payouts",
        json={
            "wallet_id": funded_usdt_wallet["id"],
            "amount": "1",
            "destination": {"type": "crypto", "address": ETH_ADDRESS},
        },
        headers=merchant.headers,
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "idempotency_key_required"


def test_idempotent_replay_and_reuse_conflict(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    wallet_id = funded_usdt_wallet["id"]
    dest = {"type": "crypto", "address": ETH_ADDRESS}
    first = create_payout(client, merchant, wallet_id, "10", dest, key="same-key")
    replay = create_payout(client, merchant, wallet_id, "10", dest, key="same-key")
    assert replay.status_code == 201
    assert replay.headers.get("Idempotent-Replayed") == "true"
    assert replay.json() == first.json()
    assert merchant.balance(wallet_id)[1] == Decimal("10.05")  # reserved once, not twice
    assert client.get("/v1/payouts", headers=merchant.headers).json()["meta"]["total"] == 1

    reused = create_payout(client, merchant, wallet_id, "20", dest, key="same-key")
    assert reused.status_code == 422 and reused.json()["error"]["code"] == "idempotency_key_reused"


def test_payout_list_filters_and_404(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    dest = {"type": "crypto", "address": ETH_ADDRESS}
    p1 = create_payout(client, merchant, funded_usdt_wallet["id"], "1", dest, key="a").json()["data"]
    create_payout(client, merchant, funded_usdt_wallet["id"], "2", dest, key="b")
    client.post(f"/v1/simulate/payouts/{p1['id']}/complete", json={}, headers=merchant.headers)
    assert client.get("/v1/payouts?status=completed", headers=merchant.headers).json()["meta"]["total"] == 1
    assert client.get("/v1/payouts?status=processing", headers=merchant.headers).json()["meta"]["total"] == 1
    assert client.get("/v1/payouts/po_missing", headers=merchant.headers).status_code == 404


def test_failed_attempt_releases_the_idempotency_key(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    dest = {"type": "crypto", "address": ETH_ADDRESS}
    failed = create_payout(client, merchant, funded_usdt_wallet["id"], "5000", dest, key="retry-me")
    assert failed.json()["error"]["code"] == "insufficient_funds"
    retry = create_payout(client, merchant, funded_usdt_wallet["id"], "5", dest, key="retry-me")
    assert retry.status_code == 201, "a failed request must not pin its idempotency key"
    assert "Idempotent-Replayed" not in retry.headers


def test_scenarios_only_apply_to_authenticated_callers(client: TestClient) -> None:
    r = client.get("/v1/wallets", headers={"X-API-Key": "bad", "X-Sandbox-Scenario": "timeout"})
    assert r.status_code == 401
