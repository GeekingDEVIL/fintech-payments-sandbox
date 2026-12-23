import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, TypeVar

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
    field_serializer,
    field_validator,
)

from app.config import SUPPORTED_CURRENCIES

T = TypeVar("T")

# What the validator accepts and what the schema advertises are the same thing, on purpose: a fuzzer
# reading the spec must produce only inputs the API takes, and the API must take nothing outside the spec.
AMOUNT_PATTERN = (
    r"^(0*[1-9]\d{0,19}(\.\d{1,8})?"
    r"|0+\.([1-9]\d{0,7}|0[1-9]\d{0,6}|00[1-9]\d{0,5}|000[1-9]\d{0,4}|0000[1-9]\d{0,3}"
    r"|00000[1-9]\d{0,2}|000000[1-9]\d?|0000000[1-9]))$"
)
Amount = Annotated[
    Decimal,
    Field(gt=0, max_digits=28, decimal_places=8),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": AMOUNT_PATTERN,
            "description": "Positive decimal as a string",
            "examples": ["25.50"],
        }
    ),
]


def _iso_date_time_only(value: Any) -> Any:
    # Pydantic also parses "1700000000" and "0.5" as timestamps; the spec says date-time, so only that passes.
    if isinstance(value, str) and re.fullmatch(r"[-+]?\d+(\.\d+)?", value):
        raise ValueError("must be an ISO 8601 date-time, not a number")
    return value


IsoDateTime = Annotated[datetime, BeforeValidator(_iso_date_time_only)]

EMAIL_PATTERN = r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})+$"
Email = Annotated[str, Field(pattern=EMAIL_PATTERN, max_length=254)]


# Every amount the API emits is a decimal string, never a JSON number; the schema says exactly that.
Money = Annotated[
    Decimal,
    WithJsonSchema(
        {"type": "string", "pattern": r"^-?\d+(\.\d{1,8})?$", "description": "Decimal amount as a string"}
    ),
]


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_serializer("*", when_used="json", check_fields=False)
    def _serialize(self, value: Any) -> Any:
        # Money is always a string on the wire; floats lose precision and break reconciliation.
        if isinstance(value, Decimal):
            return format(value.quantize(Decimal("0.00000001")).normalize(), "f")
        return value


class Envelope[T](ApiModel):
    data: T


class ErrorDetail(ApiModel):
    code: str
    message: str
    details: Any = None
    request_id: str | None = None


class ErrorResponse(ApiModel):
    """The one shape every non-2xx response has."""

    error: ErrorDetail


class PageMeta(ApiModel):
    limit: int
    offset: int
    total: int
    has_more: bool


class Page[T](ApiModel):
    data: list[T]
    meta: PageMeta


# ---------- merchants ----------


class MerchantCreate(ApiModel):
    name: str = Field(min_length=2, max_length=120)
    email: Email


class MerchantOut(ApiModel):
    id: str
    name: str
    email: str
    created_at: datetime


class MerchantWithKey(MerchantOut):
    api_key: str = Field(description="Shown once. Store it securely.")


# ---------- wallets ----------


class WalletCreate(ApiModel):
    currency: str = Field(json_schema_extra={"enum": list(SUPPORTED_CURRENCIES)})

    @field_validator("currency")
    @classmethod
    def _supported(cls, v: str) -> str:
        v = v.upper()
        if v not in SUPPORTED_CURRENCIES:
            raise ValueError(f"unsupported currency; supported: {', '.join(SUPPORTED_CURRENCIES)}")
        return v


class WalletOut(ApiModel):
    id: str
    currency: str
    available_balance: Money
    pending_balance: Money
    created_at: datetime


# ---------- deposits ----------


class DepositCreate(ApiModel):
    wallet_id: str
    amount: Amount
    reference: str | None = Field(default=None, max_length=120)
    metadata: dict[str, Any] | None = None


class DepositOut(ApiModel):
    id: str
    wallet_id: str
    amount: Money
    currency: str
    status: Literal["pending", "confirmed", "failed"]
    address: str
    tx_hash: str | None
    confirmations: int
    reference: str | None
    failure_reason: str | None
    metadata: dict[str, Any] | None = Field(default=None, validation_alias="metadata_")
    created_at: datetime
    confirmed_at: datetime | None


class DepositConfirm(ApiModel):
    tx_hash: str | None = Field(default=None, max_length=120)
    confirmations: int = Field(default=12, ge=1, le=10_000)


class FailRequest(ApiModel):
    reason: str = Field(default="simulated_failure", max_length=200)


# ---------- payouts ----------


class CryptoDestination(ApiModel):
    type: Literal["crypto"]
    address: str = Field(min_length=20, max_length=120)
    network: str | None = Field(default=None, max_length=30)


class BankDestination(ApiModel):
    type: Literal["bank"]
    account_holder: str = Field(min_length=2, max_length=120)
    iban: str = Field(min_length=15, max_length=34)
    bic: str = Field(min_length=8, max_length=11)
    bank_country: str | None = Field(default=None, min_length=2, max_length=2)


class PayoutCreate(ApiModel):
    wallet_id: str
    amount: Amount
    destination: CryptoDestination | BankDestination = Field(discriminator="type")
    reference: str | None = Field(default=None, max_length=120)
    metadata: dict[str, Any] | None = None


class PayoutOut(ApiModel):
    id: str
    wallet_id: str
    amount: Money
    fee: Money
    currency: str
    status: Literal["processing", "completed", "failed", "cancelled"]
    destination_type: str
    destination: dict[str, Any]
    reference: str | None
    tx_hash: str | None
    failure_reason: str | None
    metadata: dict[str, Any] | None = Field(default=None, validation_alias="metadata_")
    created_at: datetime
    completed_at: datetime | None


class PayoutComplete(ApiModel):
    tx_hash: str | None = Field(default=None, max_length=120)


# ---------- ledger ----------


class LedgerEntryOut(ApiModel):
    id: str
    wallet_id: str
    type: str
    amount: Money
    balance_after: Money
    currency: str
    reference_type: str
    reference_id: str
    description: str | None
    created_at: datetime


# ---------- webhooks ----------


class WebhookCreate(ApiModel):
    url: str = Field(pattern=r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[^\s]*)?$", max_length=500)
    events: list[str] = Field(default=["*"], min_length=1)
    description: str | None = Field(default=None, max_length=200)


class WebhookOut(ApiModel):
    id: str
    url: str
    events: list[str]
    description: str | None
    active: bool
    created_at: datetime


class WebhookWithSecret(WebhookOut):
    secret: str = Field(description="Shown once. Use it to verify X-Sandbox-Signature.")


class WebhookDeliveryOut(ApiModel):
    id: str
    endpoint_id: str
    event_id: str
    attempt: int
    status: str
    response_status: int | None
    response_body: str | None
    error: str | None
    duration_ms: int | None
    created_at: datetime
    delivered_at: datetime | None


class WebhookEventOut(ApiModel):
    id: str
    type: str
    payload: dict[str, Any]
    created_at: datetime
