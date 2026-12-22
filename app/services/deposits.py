import secrets
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import CRYPTO_CURRENCIES
from app.errors import Conflict, NotFound
from app.ids import new_id
from app.models import Deposit, Merchant, utcnow
from app.schemas import DepositCreate
from app.services import ledger


def _deposit_address(currency: str) -> str:
    if currency == "BTC":
        return "bc1q" + secrets.token_hex(19)
    if currency in CRYPTO_CURRENCIES:
        return "0x" + secrets.token_hex(20)
    return "VA-" + secrets.token_hex(8).upper()  # virtual account reference for fiat


def get_deposit(db: Session, merchant: Merchant, deposit_id: str) -> Deposit:
    deposit = db.scalar(select(Deposit).where(Deposit.id == deposit_id, Deposit.merchant_id == merchant.id))
    if deposit is None:
        raise NotFound("deposit", deposit_id)
    return deposit


def create_deposit(db: Session, merchant: Merchant, payload: DepositCreate) -> Deposit:
    wallet = ledger.get_wallet(db, merchant.id, payload.wallet_id)
    deposit = Deposit(
        id=new_id("dep"),
        merchant_id=merchant.id,
        wallet_id=wallet.id,
        amount=ledger.quantize(payload.amount),
        currency=wallet.currency,
        status="pending",
        address=_deposit_address(wallet.currency),
        reference=payload.reference,
        metadata_=payload.metadata,
    )
    db.add(deposit)
    db.commit()
    db.refresh(deposit)
    return deposit


def confirm_deposit(
    db: Session, merchant: Merchant, deposit_id: str, tx_hash: str | None, confirmations: int
) -> Deposit:
    deposit = get_deposit(db, merchant, deposit_id)
    if deposit.status == "confirmed":
        return deposit  # confirming twice is a no-op, never a double credit
    if deposit.status != "pending":
        raise Conflict("invalid_state", f"Deposit {deposit.id} is {deposit.status} and cannot be confirmed")
    wallet = ledger.get_wallet(db, merchant.id, deposit.wallet_id, for_update=True)
    ledger.credit(
        db,
        wallet,
        Decimal(deposit.amount),
        "deposit",
        "deposit",
        deposit.id,
        f"Deposit {deposit.id} confirmed",
    )
    deposit.status = "confirmed"
    deposit.tx_hash = tx_hash or ("0x" + secrets.token_hex(32))
    deposit.confirmations = confirmations
    deposit.confirmed_at = utcnow()
    db.commit()
    db.refresh(deposit)
    return deposit


def fail_deposit(db: Session, merchant: Merchant, deposit_id: str, reason: str) -> Deposit:
    deposit = get_deposit(db, merchant, deposit_id)
    if deposit.status != "pending":
        raise Conflict("invalid_state", f"Deposit {deposit.id} is {deposit.status} and cannot be failed")
    deposit.status = "failed"
    deposit.failure_reason = reason
    db.commit()
    db.refresh(deposit)
    return deposit
