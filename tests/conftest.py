import os
from collections.abc import Iterator
from decimal import Decimal

# Configure before the app is imported: in-memory SQLite, instant webhook retries, short fault timeouts.
os.environ.setdefault("SANDBOX_DATABASE_URL", "sqlite://")
os.environ["SANDBOX_WEBHOOK_RETRY_SCHEDULE"] = "0,0"
os.environ["SANDBOX_SCENARIO_TIMEOUT_SECONDS"] = "0.05"
os.environ["SANDBOX_ADMIN_API_KEY"] = "test-admin-key"
os.environ["SANDBOX_RATE_LIMIT_PER_MINUTE"] = "10000"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import rate_limiter  # noqa: E402
from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402

ADMIN_HEADERS = {"X-Admin-Key": "test-admin-key"}
VALID_IBAN = "GB82 WEST 1234 5698 7654 32"
VALID_BIC = "DEUTDEFF"
ETH_ADDRESS = "0x742d35Cc6634C0532925a3b844Bc454e4438f44e"


@pytest.fixture(autouse=True)
def clean_database() -> Iterator[None]:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    rate_limiter.reset()
    yield


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


class MerchantContext:
    def __init__(self, client: TestClient, data: dict):
        self.client = client
        self.id = data["id"]
        self.api_key = data["api_key"]
        self.headers = {"X-API-Key": self.api_key}

    def create_wallet(self, currency: str) -> dict:
        r = self.client.post("/v1/wallets", json={"currency": currency}, headers=self.headers)
        assert r.status_code == 201, r.text
        return r.json()["data"]

    def fund_wallet(self, wallet_id: str, amount: str) -> dict:
        r = self.client.post(
            "/v1/deposits", json={"wallet_id": wallet_id, "amount": amount}, headers=self.headers
        )
        assert r.status_code == 201, r.text
        deposit = r.json()["data"]
        r = self.client.post(f"/v1/simulate/deposits/{deposit['id']}/confirm", json={}, headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def wallet(self, wallet_id: str) -> dict:
        r = self.client.get(f"/v1/wallets/{wallet_id}", headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def balance(self, wallet_id: str) -> tuple[Decimal, Decimal]:
        w = self.wallet(wallet_id)
        return Decimal(w["available_balance"]), Decimal(w["pending_balance"])


@pytest.fixture
def merchant(client: TestClient) -> MerchantContext:
    r = client.post(
        "/v1/admin/merchants",
        json={"name": "Acme Payments", "email": "acme@example.com"},
        headers=ADMIN_HEADERS,
    )
    assert r.status_code == 201, r.text
    return MerchantContext(client, r.json()["data"])


@pytest.fixture
def funded_usdt_wallet(merchant: MerchantContext) -> dict:
    wallet = merchant.create_wallet("USDT")
    merchant.fund_wallet(wallet["id"], "1000")
    return merchant.wallet(wallet["id"])
