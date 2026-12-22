import csv
import io

from fastapi.testclient import TestClient

from app.auth import rate_limiter
from app.config import Settings, get_settings
from app.main import app
from tests.conftest import ETH_ADDRESS, MerchantContext


def test_transactions_filter_and_csv_report(
    client: TestClient, merchant: MerchantContext, funded_usdt_wallet: dict
) -> None:
    eur = merchant.create_wallet("EUR")
    merchant.fund_wallet(eur["id"], "300")
    client.post(
        "/v1/payouts",
        json={
            "wallet_id": funded_usdt_wallet["id"],
            "amount": "100",
            "destination": {"type": "crypto", "address": ETH_ADDRESS},
        },
        headers={**merchant.headers, "Idempotency-Key": "csv"},
    )
    all_entries = client.get("/v1/transactions", headers=merchant.headers).json()
    assert all_entries["meta"]["total"] == 3
    usdt_only = client.get(
        f"/v1/transactions?wallet_id={funded_usdt_wallet['id']}", headers=merchant.headers
    ).json()
    assert usdt_only["meta"]["total"] == 2
    assert client.get("/v1/transactions?type=deposit", headers=merchant.headers).json()["meta"]["total"] == 2

    r = client.get(
        f"/v1/reports/transactions.csv?wallet_id={funded_usdt_wallet['id']}", headers=merchant.headers
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert [row["type"] for row in rows] == ["deposit", "payout"]
    assert rows[0]["amount"] == "1000.00000000" and rows[1]["amount"] == "-100.50000000"
    assert rows[1]["balance_after"] == "899.50000000"


def test_fault_injection_scenarios(client: TestClient, merchant: MerchantContext) -> None:
    r = client.get("/v1/wallets", headers={**merchant.headers, "X-Sandbox-Scenario": "server_error"})
    assert r.status_code == 500 and r.json()["error"]["code"] == "sandbox_forced_error"
    r = client.get("/v1/wallets", headers={**merchant.headers, "X-Sandbox-Scenario": "rate_limited"})
    assert r.status_code == 429
    r = client.get("/v1/wallets", headers={**merchant.headers, "X-Sandbox-Scenario": "timeout"})
    assert r.status_code == 200  # short timeout in tests, but the request completes
    r = client.get("/v1/wallets", headers={**merchant.headers, "X-Sandbox-Scenario": "malformed_json"})
    assert r.status_code == 200 and r.text.startswith("{not")
    r = client.get("/v1/wallets", headers={**merchant.headers, "X-Sandbox-Scenario": "bogus"})
    assert r.status_code == 400 and "supported" in r.json()["error"]["details"]


def test_rate_limit_enforced(client: TestClient, merchant: MerchantContext) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        rate_limit_per_minute=3, admin_api_key="test-admin-key"
    )
    rate_limiter.reset()
    try:
        for _ in range(3):
            assert client.get("/v1/me", headers=merchant.headers).status_code == 200
        r = client.get("/v1/me", headers=merchant.headers)
        assert r.status_code == 429
        assert r.json()["error"] == {
            "code": "rate_limited",
            "message": "Too many requests; retry after a minute",
            "details": {"retry_after_seconds": 60},
            "request_id": r.headers["X-Request-Id"],
        }
    finally:
        app.dependency_overrides.clear()
