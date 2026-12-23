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
