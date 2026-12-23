"""Sandbox-only controls that stand in for the outside world: the blockchain confirming a deposit,
a bank or chain settling a payout, or either of them failing."""

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.orm import Session

from app.auth import get_current_merchant
from app.database import get_db
from app.models import Merchant
from app.routers.common import MERCHANT_ERRORS, envelope, merchant_dependencies
from app.schemas import DepositConfirm, DepositOut, Envelope, FailRequest, PayoutComplete, PayoutOut
from app.services import deposits, payouts, webhooks

router = APIRouter(
    prefix="/v1/simulate", tags=["simulate"], dependencies=merchant_dependencies, responses=MERCHANT_ERRORS
)


@router.post(
    "/deposits/{deposit_id}/confirm",
    response_model=Envelope[DepositOut],
    summary="Simulate on-chain / bank confirmation of a deposit",
)
def confirm_deposit(
    deposit_id: str,
    background: BackgroundTasks,
    payload: DepositConfirm | None = None,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    payload = payload or DepositConfirm()
    before = deposits.get_deposit(db, merchant, deposit_id).status
    deposit = deposits.confirm_deposit(db, merchant, deposit_id, payload.tx_hash, payload.confirmations)
    body = envelope(DepositOut, deposit)
    if before != "confirmed":
        webhooks.emit(db, merchant.id, "deposit.confirmed", body["data"], background)
    return body


@router.post(
    "/deposits/{deposit_id}/fail", response_model=Envelope[DepositOut], summary="Simulate a failed deposit"
)
def fail_deposit(
    deposit_id: str,
    background: BackgroundTasks,
    payload: FailRequest | None = None,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    payload = payload or FailRequest()
    deposit = deposits.fail_deposit(db, merchant, deposit_id, payload.reason)
    body = envelope(DepositOut, deposit)
    webhooks.emit(db, merchant.id, "deposit.failed", body["data"], background)
    return body


@router.post(
    "/payouts/{payout_id}/complete",
    response_model=Envelope[PayoutOut],
    summary="Simulate settlement of a payout",
)
def complete_payout(
    payout_id: str,
    background: BackgroundTasks,
    payload: PayoutComplete | None = None,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    payload = payload or PayoutComplete()
    before = payouts.get_payout(db, merchant, payout_id).status
    payout = payouts.complete_payout(db, merchant, payout_id, payload.tx_hash)
    body = envelope(PayoutOut, payout)
    if before != "completed":
        webhooks.emit(db, merchant.id, "payout.completed", body["data"], background)
    return body


@router.post(
    "/payouts/{payout_id}/fail",
    response_model=Envelope[PayoutOut],
    summary="Simulate a failed payout (funds are returned)",
)
def fail_payout(
    payout_id: str,
    background: BackgroundTasks,
    payload: FailRequest | None = None,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    payload = payload or FailRequest()
    payout = payouts.fail_payout(db, merchant, payout_id, payload.reason)
    body = envelope(PayoutOut, payout)
    webhooks.emit(db, merchant.id, "payout.failed", body["data"], background)
    return body
