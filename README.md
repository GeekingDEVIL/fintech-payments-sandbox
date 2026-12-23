# Fintech Payments Sandbox

> **A payments platform built to be tested: wallets, deposits, payouts, an immutable ledger, signed webhooks with retries, idempotency keys and fault injection on demand.**

[![CI](https://github.com/GeekingDEVIL/fintech-payments-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/GeekingDEVIL/fintech-payments-sandbox/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![Coverage](https://img.shields.io/badge/coverage-97%25-brightgreen)
![Docker](https://img.shields.io/badge/docker-compose-2496ED?logo=docker&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-blue)

<p align="center">
  <img src="docs/images/swagger-ui.png" alt="Swagger UI listing the sandbox endpoints grouped by merchants, wallets, deposits, payouts, webhooks and admin" width="920">
</p>
<p align="center"><em>Swagger UI: the full API grouped by resource, every endpoint documented and runnable</em></p>

<table>
  <tr>
    <td align="center"><img src="docs/images/redoc.png" alt="ReDoc rendering of the sandbox OpenAPI document" width="920"><br><em>The same OpenAPI document in ReDoc, which the API suites verify responses against</em></td>
  </tr>
</table>

A self-contained **payments platform built to be tested**. It behaves like the backend of a crypto/fiat
payment processor: merchants, multi-currency wallets, deposits, payouts to crypto addresses or IBAN bank
accounts, an immutable ledger, **HMAC-signed webhooks with retries**, **idempotency keys**, rate limiting
and **fault injection**.

Why it exists: most QA automation portfolios test someone else's demo site. This repo is the **system under
test** that the rest of my automation projects target (API suites, webhook testing, contract tests, load
tests), so every edge case a payments QA engineer cares about is available on demand, offline, in one
`docker compose up`.

## At a glance

| | |
| --- | --- |
| **What** | The system under test for the rest of this portfolio: a FastAPI backend that behaves like a crypto/fiat payment processor |
| **Key numbers** | ~25 endpoints, 8 currencies, 8 webhook event types, 59 tests at 97% coverage, Postgres in CI and SQLite for a one-command local start |
| **Stack** | Python 3.12/3.13 · FastAPI · SQLAlchemy 2 · PostgreSQL · Docker Compose · GitHub Actions |
| **What it proves** | Double-entry ledger with balance replay, HMAC-signed webhooks with a retry schedule, idempotency that returns the original response, admin-controlled chaos (latency, errors, clock skew) |
| **Run it** | `make dev` then open the Swagger UI at port 8000 |

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [API overview](#api-overview)
- [Configuration](#configuration)
- [Development](#development)
- [Design decisions](#design-decisions)
- [Projects that test this sandbox](#projects-that-test-this-sandbox)
- [Author](#author)
- [Part of the QA engineering portfolio](#part-of-the-qa-engineering-portfolio)
- [License](#license)

## Features

| Area | What you get |
| --- | --- |
| Merchants & auth | Admin-provisioned merchants, hashed API keys (`X-API-Key`), key rotation, per-merchant rate limits with `X-RateLimit-*` headers |
| Wallets | One wallet per currency (USDT, USDC, BTC, ETH, USD, EUR, GBP, INR), `available` vs `pending` balances, 8-decimal precision, money as strings |
| Deposits | Deposit intents with generated addresses, `pending → confirmed / failed`, idempotent confirmation (never double-credits) |
| Payouts | `processing → completed / failed / cancelled` state machine, fee calculation, funds reserved then settled or released, IBAN mod-97 + BIC + crypto address validation |
| Ledger | Every balance change is a `LedgerEntry` with `balance_after`; filterable list + CSV report |
| Webhooks | Endpoint registration (secret shown once), 8 event types, `X-Sandbox-Signature: t=…,v1=…` HMAC-SHA256, automatic retries on a configurable schedule, full delivery log, test + manual retry endpoints |
| Idempotency | `Idempotency-Key` required on payouts, optional on deposits; replays return the stored response with `Idempotent-Replayed: true`; reuse with a different body is a 422 |
| Fault injection | `X-Sandbox-Scenario: server_error \| timeout \| rate_limited \| malformed_json` on any request |
| Simulation | `/v1/simulate/*` stands in for the blockchain and the bank: confirm or fail deposits, complete or fail payouts |
| Security controls | Hashed keys compared in constant time, per-address throttle on failed authentications (`SANDBOX_AUTH_FAILURES_PER_MINUTE`), webhook destination policy that blocks private/loopback/metadata addresses when `SANDBOX_WEBHOOK_ALLOW_PRIVATE_URLS=false`, `no-store`/`nosniff`/`DENY`/CSP headers on every response, request bodies capped at `SANDBOX_MAX_BODY_BYTES` (413), `X-Request-Id` validated before it is echoed, API keys declared as OpenAPI security schemes |
| Observability | `X-Request-Id` on every response, consistent `{"error": {"code", "message", "details"}}` shape, `/health`, `/ready`, OpenAPI docs at `/docs` |

## Architecture

```mermaid
flowchart LR
    subgraph Client["Test suites / merchants"]
        A[API tests · Postman · k6]
    end

    subgraph API["FastAPI app"]
        M[Middleware: request id, rate-limit headers]
        AU[Auth: X-API-Key / X-Admin-Key]
        SC[Fault injection: X-Sandbox-Scenario]
        ID[Idempotency guard]
        R1[/wallets/]
        R2[/deposits/]
        R3[/payouts/]
        R4[/webhooks/]
        R5[/simulate/]
        L[(Ledger service)]
        WH[Webhook dispatcher<br/>sign · deliver · retry]
    end

    subgraph Data
        DB[(SQLite or PostgreSQL)]
    end

    subgraph Outside["Outside world (simulated)"]
        CH[Blockchain / bank]
        REC[Merchant webhook receiver<br/>tools/webhook_receiver.py]
    end

    A --> M --> AU --> SC --> ID --> R1 & R2 & R3 & R4 & R5
    R2 & R3 --> L --> DB
    R5 -. "confirm / fail / complete" .-> CH
    R2 & R3 & R5 --> WH
    WH -- "POST signed JSON, retries 1s/5s/30s" --> REC
    WH --> DB
```

### Payout lifecycle

```mermaid
stateDiagram-v2
    [*] --> processing: POST /v1/payouts (funds reserved, fee applied)
    processing --> completed: POST /v1/simulate/payouts/{id}/complete
    processing --> failed: POST /v1/simulate/payouts/{id}/fail (funds released)
    processing --> cancelled: POST /v1/payouts/{id}/cancel (funds released)
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

## Quick start

### Docker (API + PostgreSQL + demo webhook receiver)

```bash
docker compose up --build
```

- API, on your machine once compose is up: `http://localhost:8000/docs` (seeded with a demo merchant; API key `sk_test_demo_merchant_key`)
- Webhook receiver, on your machine: `http://localhost:9000/received`

### Local

```bash
python -m venv .venv && source .venv/bin/activate
make install          # pip install -e ".[dev]"
make seed             # demo merchant + funded wallets in ./sandbox.db
make run              # http://localhost:8000/docs
```

### A full flow in five requests

```bash
BASE=http://localhost:8000
KEY="X-API-Key: sk_test_demo_merchant_key"

# 1. Wallets
curl -s -H "$KEY" $BASE/v1/wallets | jq '.data[] | {id, currency, available_balance}'
WALLET=$(curl -s -H "$KEY" $BASE/v1/wallets | jq -r '.data[] | select(.currency=="USDT") | .id')

# 2. Register a webhook (point it at the receiver from docker compose)
curl -s -H "$KEY" -H 'Content-Type: application/json' $BASE/v1/webhooks \
  -d '{"url":"http://webhook-receiver:9000/webhooks","events":["*"]}' | jq '.data | {id, secret}'

# 3. Create a payout (Idempotency-Key is required)
curl -s -H "$KEY" -H 'Content-Type: application/json' -H 'Idempotency-Key: order-1001' $BASE/v1/payouts \
  -d "{\"wallet_id\":\"$WALLET\",\"amount\":\"250\",\"destination\":{\"type\":\"crypto\",\"address\":\"0x742d35Cc6634C0532925a3b844Bc454e4438f44e\"}}" \
  | jq '.data | {id, status, amount, fee}'

# 4. Replay the same request: same response, nothing charged twice
curl -si -H "$KEY" -H 'Content-Type: application/json' -H 'Idempotency-Key: order-1001' $BASE/v1/payouts \
  -d "{\"wallet_id\":\"$WALLET\",\"amount\":\"250\",\"destination\":{\"type\":\"crypto\",\"address\":\"0x742d35Cc6634C0532925a3b844Bc454e4438f44e\"}}" \
  | grep -i idempotent-replayed

# 5. Settle it (what the chain would do) and download the ledger
PAYOUT=$(curl -s -H "$KEY" "$BASE/v1/payouts?status=processing" | jq -r '.data[0].id')
curl -s -X POST -H "$KEY" $BASE/v1/simulate/payouts/$PAYOUT/complete | jq '.data.status'
curl -s -H "$KEY" $BASE/v1/reports/transactions.csv
```

## API overview

| Method | Path | Auth | Notes |
| --- | --- | --- | --- |
| `GET` | `/health`, `/ready` | none | liveness / readiness (checks DB) |
| `POST` | `/v1/admin/merchants` | admin | returns the API key **once** |
| `GET` | `/v1/admin/merchants` | admin | paginated |
| `POST` | `/v1/admin/merchants/{id}/rotate-key` | admin | old key stops working immediately |
| `GET` | `/v1/me` | merchant | the merchant behind the key |
| `POST` `GET` | `/v1/wallets`, `/v1/wallets/{id}` | merchant | one wallet per currency (409 on duplicate) |
| `POST` `GET` | `/v1/deposits`, `/v1/deposits/{id}` | merchant | optional `Idempotency-Key`; filters `status`, `wallet_id` |
| `POST` `GET` | `/v1/payouts`, `/v1/payouts/{id}` | merchant | `Idempotency-Key` **required** |
| `POST` | `/v1/payouts/{id}/cancel` | merchant | only while `processing` |
| `GET` | `/v1/transactions` | merchant | filters `wallet_id`, `type`, `from`, `to` |
| `GET` | `/v1/reports/transactions.csv` | merchant | CSV download |
| `POST` `GET` `DELETE` | `/v1/webhooks`, `/v1/webhooks/{id}` | merchant | secret returned once; delete deactivates |
| `POST` | `/v1/webhooks/{id}/test` | merchant | emits `webhook.test` |
| `GET` | `/v1/webhooks/{id}/deliveries` | merchant | every attempt with status, response, duration |
| `POST` | `/v1/webhook-deliveries/{id}/retry` | merchant | manual retry |
| `GET` | `/v1/webhook-events`, `/v1/webhook-event-types` | merchant | |
| `POST` | `/v1/simulate/deposits/{id}/confirm` · `/fail` | merchant | the "blockchain" |
| `POST` | `/v1/simulate/payouts/{id}/complete` · `/fail` | merchant | the "bank / chain" |

Pagination: `?limit=&offset=` → `{"data": [...], "meta": {"limit", "offset", "total", "has_more"}}`.

### Error shape

```json
{
  "error": {
    "code": "insufficient_funds",
    "message": "Wallet wal_… has 1000 USDT available; 1005 required",
    "details": {"available_balance": "1000.00000000", "required": "1005.00000000"},
    "request_id": "req_2c00b25f41794808"
  }
}
```

| Status | Codes |
| --- | --- |
| 400 | `idempotency_key_required`, `idempotency_key_invalid`, `unknown_scenario` |
| 401 | `unauthorized` |
| 404 | `not_found` |
| 409 | `merchant_exists`, `wallet_exists`, `invalid_state`, `idempotency_key_in_progress` |
| 422 | `validation_error`, `insufficient_funds`, `invalid_iban`, `invalid_bic`, `invalid_crypto_address`, `destination_currency_mismatch`, `idempotency_key_reused`, `unknown_event_type` |
| 429 | `rate_limited` |
| 500 | `sandbox_forced_error` (only via `X-Sandbox-Scenario`) |

### Verifying a webhook signature

```python
import hashlib, hmac, time

def verify(secret: str, header: str, body: bytes, tolerance: int = 300) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    ts, provided = int(parts["t"]), parts["v1"]
    if abs(time.time() - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided)
```

The same function lives in `app/signature.py` and is used by `tools/webhook_receiver.py`. Headers on every
delivery: `X-Sandbox-Signature`, `X-Sandbox-Event-Id`, `X-Sandbox-Event-Type`, `X-Sandbox-Delivery-Id`,
`X-Sandbox-Attempt`.

## Configuration

Every setting is an environment variable prefixed `SANDBOX_` (see `.env.example`).

| Variable | Default | Purpose |
| --- | --- | --- |
| `SANDBOX_DATABASE_URL` | `sqlite:///./sandbox.db` | any SQLAlchemy URL; compose uses PostgreSQL |
| `SANDBOX_DB_POOL_SIZE` / `SANDBOX_DB_MAX_OVERFLOW` / `SANDBOX_DB_POOL_TIMEOUT_SECONDS` | `40` / `20` / `5` | connection pool; sized to the 40 request threads so overload fails fast instead of hanging |
| `SANDBOX_ADMIN_API_KEY` | `admin-dev-key-change-me` | `X-Admin-Key` |
| `SANDBOX_SEED_DEMO_DATA` | `false` | seed the demo merchant on startup |
| `SANDBOX_WEBHOOK_RETRY_SCHEDULE` | `1,5,30` | seconds between retries; attempts = entries + 1 |
| `SANDBOX_WEBHOOK_TIMEOUT_SECONDS` | `5` | per delivery |
| `SANDBOX_PAYOUT_FEE_PERCENT` | `0.5` | reserved with the payout amount |
| `SANDBOX_RATE_LIMIT_PER_MINUTE` | `600` | per merchant |
| `SANDBOX_SCENARIO_TIMEOUT_SECONDS` | `10` | sleep for `X-Sandbox-Scenario: timeout` |

## Development

```bash
make test        # pytest with coverage (fails under 85%)
make lint        # ruff check + format check
make typecheck   # mypy app tools
make openapi     # export docs/openapi.json
```

CI (`.github/workflows/ci.yml`) runs lint, mypy and the suite on Python 3.12 and 3.13 with SQLite, the
suite again against a PostgreSQL 16 service, then builds the Docker image, boots it and smoke-tests
`/ready` and an authenticated call. The OpenAPI spec is uploaded as a build artifact on every run.

## Design decisions

- **Money is `Decimal`, serialised as strings.** Floats break reconciliation; the ledger stores
  `Numeric(28, 8)`, the API never emits a JSON number for an amount, and the OpenAPI schema declares
  every amount as a string so contract tests can enforce it.
- **Reserve, then settle or release.** A payout moves funds from `available` to `pending` on creation.
  Completion only reduces `pending`; failure or cancellation moves them back and writes a
  `payout_reversal` ledger entry. The balance is never recalculated from history at request time.
- **Idempotency is reserved first, then stored.** The guard inserts the key before any work happens and
  lets the database's unique constraint serialise concurrent requests, so it holds across processes. A
  replay returns the identical body and status, a duplicate still in flight gets `409
  idempotency_key_in_progress`, a reused key with a different body is `422 idempotency_key_reused`, and a
  failed attempt releases the key so the client can retry it.
- **Webhooks are asynchronous and auditable.** Delivery runs after the response is sent, each attempt is
  a row, and a merchant can read the response body the receiver returned. The retry schedule is
  configurable so tests can run it in milliseconds.
- **Fault injection is a header, not a config flag.** Clients can test their own timeout, 5xx and
  malformed-response handling without redeploying the sandbox or coordinating state. Scenarios run only
  after authentication, so an anonymous caller cannot use the timeout scenario to tie up workers.
- **One error shape everywhere.** Validation errors from the framework are rewritten into the same
  envelope as domain errors so consumers only parse one format.
- **Simulation endpoints are explicit.** The outside world (chain confirmations, bank settlement) is
  modelled as `/v1/simulate/*` calls so tests are deterministic and never wait on timers.

## Projects that test this sandbox

- [hrm-hybrid-test-framework](https://github.com/GeekingDEVIL/hrm-hybrid-test-framework) and
  [hrm-playwright-bdd-framework](https://github.com/GeekingDEVIL/hrm-playwright-bdd-framework) show the
  UI + API automation style; the API, webhook, contract and performance suites targeting this sandbox are
  published as separate repositories.

## Author

**Akash Jadon** · SDET / QA Automation Engineer · Greater Noida (Delhi NCR), India

[![LinkedIn](https://img.shields.io/badge/LinkedIn-akash--jadon-0A66C2?logo=linkedin&logoColor=white)](https://www.linkedin.com/in/akash-jadon-708aa3144)
[![GitHub](https://img.shields.io/badge/GitHub-GeekingDEVIL-181717?logo=github&logoColor=white)](https://github.com/GeekingDEVIL)

Four-plus years owning end-to-end quality for fintech and crypto payment platforms (a self-hosted stablecoin payments
product, a crypto and NFT marketplace), five-plus in tech: UI, API, mobile and webhook automation with Playwright,
Selenium, Appium and Rest Assured, the CI pipelines and reports around them, and lately LLM safety evaluation. This
portfolio is how I work: every suite targets a real system, finds real defects, and ships with its pipeline and its report.

## Part of the QA engineering portfolio

Fifteen repositories, one system under test, one way of working. Each suite is built to find real defects and ships with its pipeline and its report.

| Area | Repository | What it shows |
| --- | --- | --- |
| UI & BDD | [hrm-hybrid-test-framework](https://github.com/GeekingDEVIL/hrm-hybrid-test-framework) | Selenium 4 + Rest Assured + Cucumber/TestNG hybrid suite on OrangeHRM, Allure with history in CI |
| UI & BDD | [hrm-playwright-bdd-framework](https://github.com/GeekingDEVIL/hrm-playwright-bdd-framework) | Playwright + TypeScript + Cucumber BDD suite: UI, API and hybrid flows, traces on failure |
| UI & BDD | [mobile-appium-framework](https://github.com/GeekingDEVIL/mobile-appium-framework) | One screen model, two drivers: Android emulator, iOS simulator and device farms from one suite |
| UI & BDD | [selenium-grid-k8s-pipeline](https://github.com/GeekingDEVIL/selenium-grid-k8s-pipeline) | Selenium Grid on Kubernetes, nodes from zero with KEDA, timing-balanced shards, merged Allure |
| UI & BDD | [accessibility-visual-regression](https://github.com/GeekingDEVIL/accessibility-visual-regression) | axe + keyboard + ARIA + visual baselines, every check paired with a broken twin that must fail |
| System under test | **fintech-payments-sandbox** (this repo) | Payments backend built to be tested: ledger, idempotency keys, signed webhooks, fault injection |
| API & integration | [payments-api-automation](https://github.com/GeekingDEVIL/payments-api-automation) | 143 pytest tests, in-process webhook receiver, contract checks against the live OpenAPI document |
| API & integration | [contract-testing-pact](https://github.com/GeekingDEVIL/contract-testing-pact) | Consumer-driven contracts with Pact, a broker and can-i-deploy in CI, WireMock for the vendor |
| API & integration | [webhook-testing-toolkit](https://github.com/GeekingDEVIL/webhook-testing-toolkit) | TypeScript library + CLI that tests both sides of a webhook: Stripe, GitHub and Standard Webhooks signatures |
| API & integration | [api-security-testing](https://github.com/GeekingDEVIL/api-security-testing) | OWASP API Top 10 checks against a hardened target and a vulnerable twin, Schemathesis fuzzing |
| Performance & data | [k6-performance-testing](https://github.com/GeekingDEVIL/k6-performance-testing) | Seven workload models, SLOs as thresholds, baseline regression gate, Grafana dashboard |
| Performance & data | [database-testing-testcontainers](https://github.com/GeekingDEVIL/database-testing-testcontainers) | PostgreSQL ledger tests on three majors: migrations, constraints, races, query plans, reconciliation |
| AI quality | [llm-eval-harness](https://github.com/GeekingDEVIL/llm-eval-harness) | 61-case safety and accuracy eval with a regression gate, run offline in CI with fake personas |
| Process & tooling | [qa-engineering-playbook](https://github.com/GeekingDEVIL/qa-engineering-playbook) | Strategy, risk-based plan, traceability, bug reports and metrics, generated from one CSV source |
| Process & tooling | [test-automation-toolkit](https://github.com/GeekingDEVIL/test-automation-toolkit) | The same test helpers in TypeScript and Python, held equal by a golden parity file |

All repositories: <https://github.com/GeekingDEVIL?tab=repositories>

## License

MIT
