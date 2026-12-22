import secrets
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import Conflict, NotFound
from app.ids import new_id
from app.models import Merchant, Payout, utcnow
from app.schemas import BankDestination, CryptoDestination, PayoutCreate
from app.services import ledger, validation


def get_payout(db: Session, merchant: Merchant, payout_id: str) -> Payout:
    payout = db.scalar(select(Payout).where(Payout.id == payout_id, Payout.merchant_id == merchant.id))
    if payout is None:
        raise NotFound("payout", payout_id)
    return payout


def compute_fee(amount: Decimal) -> Decimal:
    percent = get_settings().payout_fee_percent
    return ledger.quantize(amount * percent / Decimal("100"))


def _validated_destination(destination: CryptoDestination | BankDestination, currency: str) -> dict:
    if isinstance(destination, BankDestination):
        return {
            "type": "bank",
            "account_holder": destination.account_holder.strip(),
            "iban": validation.validate_iban(destination.iban),
            "bic": validation.validate_bic(destination.bic),
            "bank_country": (
                destination.bank_country or validation.normalize_iban(destination.iban)[:2]
            ).upper(),
        }
    return {
        "type": "crypto",
        "address": validation.validate_crypto_address(destination.address, currency),
        "network": destination.network,
    }


def create_payout(db: Session, merchant: Merchant, payload: PayoutCreate) -> Payout:
    wallet = ledger.get_wallet(db, merchant.id, payload.wallet_id, for_update=True)
    destination = _validated_destination(payload.destination, wallet.currency)
    amount = ledger.quantize(payload.amount)
    fee = compute_fee(amount)
    payout = Payout(
        id=new_id("po"),
        merchant_id=merchant.id,
        wallet_id=wallet.id,
        amount=amount,
        fee=fee,
        currency=wallet.currency,
        status="processing",
        destination_type=destination["type"],
        destination=destination,
        reference=payload.reference,
        metadata_=payload.metadata,
    )
    db.add(payout)
    ledger.reserve(
        db, wallet, amount + fee, "payout", "payout", payout.id, f"Payout {payout.id} (incl. fee {fee})"
    )
    db.commit()
    db.refresh(payout)
    return payout


def complete_payout(db: Session, merchant: Merchant, payout_id: str, tx_hash: str | None) -> Payout:
    payout = get_payout(db, merchant, payout_id)
    if payout.status == "completed":
        return payout
    if payout.status != "processing":
        raise Conflict("invalid_state", f"Payout {payout.id} is {payout.status} and cannot be completed")
    wallet = ledger.get_wallet(db, merchant.id, payout.wallet_id, for_update=True)
    ledger.settle(wallet, Decimal(payout.amount) + Decimal(payout.fee))
    payout.status = "completed"
    payout.tx_hash = tx_hash or (
        ("0x" + secrets.token_hex(32)) if payout.destination_type == "crypto" else None
    )
    payout.completed_at = utcnow()
    db.commit()
    db.refresh(payout)
    return payout


def _reverse(db: Session, merchant: Merchant, payout: Payout, new_status: str, reason: str | None) -> Payout:
    wallet = ledger.get_wallet(db, merchant.id, payout.wallet_id, for_update=True)
    ledger.release(
        db,
        wallet,
        Decimal(payout.amount) + Decimal(payout.fee),
        "payout_reversal",
        "payout",
        payout.id,
        f"Payout {payout.id} {new_status}: funds returned",
    )
    payout.status = new_status
    payout.failure_reason = reason
    payout.completed_at = utcnow()
    db.commit()
    db.refresh(payout)
    return payout


def fail_payout(db: Session, merchant: Merchant, payout_id: str, reason: str) -> Payout:
    payout = get_payout(db, merchant, payout_id)
    if payout.status != "processing":
        raise Conflict("invalid_state", f"Payout {payout.id} is {payout.status} and cannot be failed")
    return _reverse(db, merchant, payout, "failed", reason)


def cancel_payout(db: Session, merchant: Merchant, payout_id: str) -> Payout:
    payout = get_payout(db, merchant, payout_id)
    if payout.status != "processing":
        raise Conflict("invalid_state", f"Payout {payout.id} is {payout.status} and cannot be cancelled")
    return _reverse(db, merchant, payout, "cancelled", "cancelled_by_merchant")
