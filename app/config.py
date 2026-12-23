from decimal import Decimal
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

SUPPORTED_CURRENCIES: tuple[str, ...] = ("USDT", "USDC", "BTC", "ETH", "USD", "EUR", "GBP", "INR")
CRYPTO_CURRENCIES: tuple[str, ...] = ("USDT", "USDC", "BTC", "ETH")


class Settings(BaseSettings):
    """Runtime configuration. Every value can be overridden with a SANDBOX_* environment variable."""

    model_config = SettingsConfigDict(env_prefix="SANDBOX_", env_file=".env", extra="ignore")

    app_name: str = "Fintech Payments Sandbox"
    environment: str = "local"
    database_url: str = "sqlite:///./sandbox.db"
    admin_api_key: str = "admin-dev-key-change-me"
    seed_demo_data: bool = False

    # Webhooks: delays in seconds between retries. Attempts = len(schedule) + 1.
    webhook_retry_schedule: str = "1,5,30"
    webhook_timeout_seconds: float = 5.0
    webhook_signature_tolerance_seconds: int = 300

    payout_fee_percent: Decimal = Decimal("0.5")
    rate_limit_per_minute: int = 600
    scenario_timeout_seconds: float = 10.0

    # Security controls. Failed authentications are throttled per client address so API keys cannot be
    # brute-forced; webhook URLs may point at private, loopback and link-local addresses only when allowed
    # (the default, because a local sandbox delivers to local receivers; production deployments set false).
    auth_failures_per_minute: int = 30
    webhook_allow_private_urls: bool = True
    max_body_bytes: int = 1_048_576

    # Connection pool for file/server databases. Under load the pool must be at least as deep as the request
    # thread pool (Starlette runs sync handlers on 40 threads), and waiting for a free connection must fail
    # fast: a 30 s wait turns an overloaded service into a hung one.
    db_pool_size: int = 40
    db_max_overflow: int = 20
    db_pool_timeout_seconds: float = 5.0

    @property
    def retry_delays(self) -> list[float]:
        return [float(x) for x in self.webhook_retry_schedule.split(",") if x.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
