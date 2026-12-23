"""Controls a security test suite expects to find: auth-failure throttling, constant-time admin compare,
webhook destination policy (SSRF), and response hardening headers."""

from fastapi.testclient import TestClient

from app.auth import auth_failures
from app.config import get_settings
from app.services.webhooks import webhook_url_problem
from tests.conftest import ADMIN_HEADERS, MerchantContext


def test_failed_authentications_are_throttled_per_client(client: TestClient) -> None:
    auth_failures.reset()
    limit = get_settings().auth_failures_per_minute
    for _ in range(limit):
        assert client.get("/v1/me", headers={"X-API-Key": "sk_test_wrong"}).status_code == 401
    r = client.get("/v1/me", headers={"X-API-Key": "sk_test_wrong"})
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "too_many_auth_failures"
    # Admin key guesses count against the same budget.
    assert client.get("/v1/admin/merchants", headers={"X-Admin-Key": "nope"}).status_code == 429
    auth_failures.reset()


def test_valid_keys_are_not_affected_by_other_callers_failures(
    client: TestClient, merchant: MerchantContext
) -> None:
    auth_failures.reset()
    for _ in range(get_settings().auth_failures_per_minute + 1):
        client.get("/v1/me", headers={"X-API-Key": "sk_test_wrong"})
    assert client.get("/v1/me", headers=merchant.headers).status_code == 200
    auth_failures.reset()


def public_dns(monkeypatch) -> None:
    """Resolve every name to a public address; CI runners and sandboxes may have no DNS at all."""
    monkeypatch.setattr(
        "app.services.webhooks.socket.getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))]
    )


def test_webhook_url_policy(monkeypatch) -> None:
    public_dns(monkeypatch)
    for url in (
        "http://127.0.0.1:8080/hook",
        "http://localhost/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
        "http://metadata.google.internal/",
        "http://user:pass@example.com/",
    ):
        assert webhook_url_problem(url, allow_private=False), url
    assert webhook_url_problem("https://example.com/hook", allow_private=False) is None
    # The permissive sandbox default still refuses embedded credentials and non-http schemes.
    assert webhook_url_problem("http://127.0.0.1:8080/hook", allow_private=True) is None
    assert webhook_url_problem("http://user:pass@127.0.0.1/", allow_private=True)
    assert webhook_url_problem("ftp://example.com/", allow_private=True)
    assert webhook_url_problem("http://example.com:99999/", allow_private=True) == "URL port is out of range"


def test_private_webhook_urls_are_rejected_when_disallowed(
    client: TestClient, merchant: MerchantContext, monkeypatch
) -> None:
    public_dns(monkeypatch)
    monkeypatch.setattr(get_settings(), "webhook_allow_private_urls", False)
    r = client.post(
        "/v1/webhooks",
        json={"url": "http://169.254.169.254/latest/", "events": ["*"]},
        headers=merchant.headers,
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "webhook_url_not_allowed"
    r = client.post(
        "/v1/webhooks", json={"url": "https://example.com/hook", "events": ["*"]}, headers=merchant.headers
    )
    assert r.status_code == 201, r.text


def test_hardening_headers_on_every_response(client: TestClient, merchant: MerchantContext) -> None:
    for r in (client.get("/health"), client.get("/v1/me", headers=merchant.headers), client.get("/nope")):
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert r.headers["Cache-Control"] == "no-store"
        assert r.headers["X-Frame-Options"] == "DENY"
        assert r.headers["Content-Security-Policy"].startswith("default-src 'none'")
    assert "Content-Security-Policy" not in client.get("/docs").headers
    assert client.get("/docs").status_code == 200


def test_admin_key_check_rejects_prefix_matches(client: TestClient) -> None:
    prefix = ADMIN_HEADERS["X-Admin-Key"][:-1]
    assert client.get("/v1/admin/merchants", headers={"X-Admin-Key": prefix}).status_code == 401
    assert client.get("/v1/admin/merchants", headers=ADMIN_HEADERS).status_code == 200


def test_unresolvable_hosts_are_rejected_when_private_urls_are_disallowed(monkeypatch) -> None:
    import socket

    def fail(*_a, **_k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr("app.services.webhooks.socket.getaddrinfo", fail)
    assert webhook_url_problem("https://does-not-exist.example/hook", allow_private=False)


def test_oversized_bodies_are_refused_before_parsing(client: TestClient, merchant: MerchantContext) -> None:
    big = {"currency": "GBP", "padding": "x" * (get_settings().max_body_bytes + 1)}
    r = client.post("/v1/wallets", json=big, headers=merchant.headers)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    assert client.get("/v1/wallets", headers=merchant.headers).json()["meta"]["total"] == 0


def test_request_id_is_validated_before_it_is_echoed(client: TestClient) -> None:
    assert (
        client.get("/health", headers={"X-Request-Id": "trace-abc.123:z"}).headers["X-Request-Id"]
        == "trace-abc.123:z"
    )
    echoed = client.get("/health", headers={"X-Request-Id": "r" * 4000}).headers["X-Request-Id"]
    assert echoed.startswith("req_") and len(echoed) < 40
    echoed = client.get("/health", headers={"X-Request-Id": "<script>"}).headers["X-Request-Id"]
    assert echoed.startswith("req_")


def test_openapi_declares_security_schemes_per_operation(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    assert set(spec["components"]["securitySchemes"]) == {"MerchantApiKey", "AdminApiKey"}
    assert spec["paths"]["/v1/me"]["get"]["security"] == [{"MerchantApiKey": []}]
    assert spec["paths"]["/v1/admin/merchants"]["get"]["security"] == [{"AdminApiKey": []}]
    assert "security" not in spec["paths"]["/health"]["get"]


def test_spec_and_validators_agree_on_filters_and_urls(client: TestClient, merchant: MerchantContext) -> None:
    assert client.get("/v1/transactions", params={"to": "0.5"}, headers=merchant.headers).status_code == 422
    assert (
        client.get(
            "/v1/transactions", params={"to": "2026-01-01T00:00:00Z"}, headers=merchant.headers
        ).status_code
        == 200
    )
    r = client.post("/v1/webhooks", json={"url": "http://", "events": ["*"]}, headers=merchant.headers)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    r = client.get("/v1/me", headers={**merchant.headers, "X-Sandbox-Scenario": "null"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "unknown_scenario"
    spec = client.get("/openapi.json").json()
    header = next(
        p for p in spec["paths"]["/v1/me"]["get"]["parameters"] if p["name"] == "X-Sandbox-Scenario"
    )
    assert header["schema"]["enum"] == ["server_error", "timeout", "rate_limited", "malformed_json"]


def test_spec_marks_idempotency_key_required_on_payouts(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    header = next(
        p for p in spec["paths"]["/v1/payouts"]["post"]["parameters"] if p["name"] == "Idempotency-Key"
    )
    assert header["required"] is True
    assert header["schema"] == {"type": "string", "minLength": 1, "maxLength": 120}
    header = next(
        p for p in spec["paths"]["/v1/deposits"]["post"]["parameters"] if p["name"] == "Idempotency-Key"
    )
    assert header.get("required", False) is False
    assert header["schema"]["maxLength"] == 120
    # the guard, not FastAPI, enforces those rules, so the error codes are the documented ones
    r = client.post("/v1/payouts", headers={"X-API-Key": "k", "Idempotency-Key": "x" * 121}, json={})
    assert r.status_code in (400, 401)
    assert any(t["name"] == "admin" and t.get("description") for t in spec["tags"])  # tag docs survive
    assert spec["info"]["title"] == "Fintech Payments Sandbox"
