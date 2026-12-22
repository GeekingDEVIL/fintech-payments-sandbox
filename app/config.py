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

    @property
    def retry_delays(self) -> list[float]:
        return [float(x) for x in self.webhook_retry_schedule.split(",") if x.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
