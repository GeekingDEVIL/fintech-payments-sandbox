"""Double-entry-lite ledger: every balance change writes a LedgerEntry with the balance after it.
Balances are never recomputed from scratch at request time; the ledger is the audit trail."""

from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import NotFound, UnprocessableEntity
from app.ids import new_id
from app.models import LedgerEntry, Wallet

PRECISION = Decimal("0.00000001")


def quantize(value: Decimal) -> Decimal:
    return value.quantize(PRECISION, rounding=ROUND_DOWN)


def get_wallet(db: Session, merchant_id: str, wallet_id: str, for_update: bool = False) -> Wallet:
    stmt = select(Wallet).where(Wallet.id == wallet_id, Wallet.merchant_id == merchant_id)
    if for_update:
        stmt = stmt.with_for_update()
    wallet = db.scalar(stmt)
    if wallet is None:
        raise NotFound("wallet", wallet_id)
    return wallet


def _record(
    db: Session,
    wallet: Wallet,
    entry_type: str,
    amount: Decimal,
    reference_type: str,
    reference_id: str,
    description: str | None,
) -> LedgerEntry:
    entry = LedgerEntry(
        id=new_id("txn"),
        merchant_id=wallet.merchant_id,
        wallet_id=wallet.id,
        type=entry_type,
        amount=quantize(amount),
        balance_after=quantize(wallet.available_balance),
        currency=wallet.currency,
        reference_type=reference_type,
        reference_id=reference_id,
        description=description,
    )
    db.add(entry)
    return entry


def credit(
    db: Session,
    wallet: Wallet,
    amount: Decimal,
    entry_type: str,
    ref_type: str,
    ref_id: str,
    description: str,
) -> LedgerEntry:
    amount = quantize(amount)
    wallet.available_balance = quantize(wallet.available_balance + amount)
    return _record(db, wallet, entry_type, amount, ref_type, ref_id, description)


def reserve(
    db: Session,
    wallet: Wallet,
    amount: Decimal,
    entry_type: str,
    ref_type: str,
    ref_id: str,
    description: str,
) -> LedgerEntry:
    """Move funds from available to pending (e.g. a payout in flight). Fails on insufficient funds."""
    amount = quantize(amount)
    if wallet.available_balance < amount:
        raise UnprocessableEntity(
            "insufficient_funds",
            f"Wallet {wallet.id} has {wallet.available_balance} {wallet.currency} available; "
            f"{amount} required",
            {"available_balance": str(wallet.available_balance), "required": str(amount)},
        )
    wallet.available_balance = quantize(wallet.available_balance - amount)
    wallet.pending_balance = quantize(wallet.pending_balance + amount)
    return _record(db, wallet, entry_type, -amount, ref_type, ref_id, description)


def settle(wallet: Wallet, amount: Decimal) -> None:
    """Pending funds have left the platform; nothing changes on the available side."""
    wallet.pending_balance = quantize(wallet.pending_balance - quantize(amount))


def release(
    db: Session,
    wallet: Wallet,
    amount: Decimal,
    entry_type: str,
    ref_type: str,
    ref_id: str,
    description: str,
) -> LedgerEntry:
    """Return pending funds to available (payout failed or cancelled)."""
    amount = quantize(amount)
    wallet.pending_balance = quantize(wallet.pending_balance - amount)
    wallet.available_balance = quantize(wallet.available_balance + amount)
    return _record(db, wallet, entry_type, amount, ref_type, ref_id, description)
