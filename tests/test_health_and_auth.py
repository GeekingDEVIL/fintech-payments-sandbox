from fastapi.testclient import TestClient

from tests.conftest import ADMIN_HEADERS, MerchantContext


def test_health_and_ready(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"
    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"
    assert ready.headers["X-Request-Id"].startswith("req_")


def test_request_id_is_echoed(client: TestClient) -> None:
    r = client.get("/health", headers={"X-Request-Id": "trace-123"})
    assert r.headers["X-Request-Id"] == "trace-123"


def test_admin_endpoints_require_admin_key(client: TestClient) -> None:
    r = client.post("/v1/admin/merchants", json={"name": "X Corp", "email": "x@example.com"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"
    r = client.post(
        "/v1/admin/merchants",
        json={"name": "X Corp", "email": "x@example.com"},
        headers={"X-Admin-Key": "nope"},
    )
    assert r.status_code == 401


def test_duplicate_merchant_email_conflicts(client: TestClient, merchant: MerchantContext) -> None:
    r = client.post(
        "/v1/admin/merchants", json={"name": "Again", "email": "acme@example.com"}, headers=ADMIN_HEADERS
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "merchant_exists"


def test_merchant_endpoints_require_api_key(client: TestClient) -> None:
    assert client.get("/v1/wallets").status_code == 401
    r = client.get("/v1/wallets", headers={"X-API-Key": "sk_test_invalid"})
    assert r.status_code == 401
    assert r.json()["error"]["message"] == "Invalid API key"


def test_me_and_rate_limit_headers(client: TestClient, merchant: MerchantContext) -> None:
    r = client.get("/v1/me", headers=merchant.headers)
    assert r.status_code == 200
    assert r.json()["data"]["id"] == merchant.id
    assert "api_key" not in r.json()["data"]
    assert r.headers["X-RateLimit-Limit"] == "10000"
    assert int(r.headers["X-RateLimit-Remaining"]) < 10000


def test_rotated_key_invalidates_old_key(client: TestClient, merchant: MerchantContext) -> None:
    r = client.post(f"/v1/admin/merchants/{merchant.id}/rotate-key", headers=ADMIN_HEADERS)
    assert r.status_code == 200
    new_key = r.json()["data"]["api_key"]
    assert client.get("/v1/me", headers=merchant.headers).status_code == 401
    assert client.get("/v1/me", headers={"X-API-Key": new_key}).status_code == 200


def test_validation_errors_use_the_error_envelope(client: TestClient) -> None:
    r = client.post("/v1/admin/merchants", json={"name": "A", "email": "not-an-email"}, headers=ADMIN_HEADERS)
    assert r.status_code == 422
    body = r.json()["error"]
    assert body["code"] == "validation_error"
    fields = {d["field"] for d in body["details"]}
    assert {"name", "email"} <= fields


def test_engine_pool_is_sized_from_settings():
    from sqlalchemy.pool import QueuePool

    from app.config import Settings
    from app.database import build_engine

    settings = Settings(db_pool_size=7, db_max_overflow=3, db_pool_timeout_seconds=1.5)
    engine = build_engine("sqlite:////tmp/pool-size-check.db", settings)
    assert isinstance(engine.pool, QueuePool)
    assert engine.pool.size() == 7
    assert engine.pool._max_overflow == 3
    assert engine.pool._timeout == 1.5


def test_init_db_retries_when_another_worker_created_the_schema_first(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    from app import database

    calls = []

    def create_all(bind):
        calls.append(bind)
        if len(calls) == 1:
            raise IntegrityError("CREATE TABLE merchants", {}, Exception("duplicate key value"))

    monkeypatch.setattr(database.Base.metadata, "create_all", create_all)
    database.init_db()
    assert len(calls) == 2
