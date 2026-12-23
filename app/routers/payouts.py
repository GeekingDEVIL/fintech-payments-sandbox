from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import get_current_merchant
from app.database import get_db
from app.idempotency import IdempotencyGuard
from app.models import Merchant, Payout
from app.routers.common import MERCHANT_ERRORS, Pagination, envelope, merchant_dependencies, page
from app.schemas import Envelope, Page, PayoutCreate, PayoutOut
from app.services import payouts, webhooks

router = APIRouter(
    prefix="/v1/payouts", tags=["payouts"], dependencies=merchant_dependencies, responses=MERCHANT_ERRORS
)


@router.post(
    "",
    response_model=Envelope[PayoutOut],
    status_code=status.HTTP_201_CREATED,
    summary="Create a payout (Idempotency-Key required)",
)
def create_payout(
    payload: PayoutCreate,
    request: Request,
    background: BackgroundTasks,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        examples=["7c9e6679-7425-40de-944b-e07fc1f90ae7"],
        min_length=1,
        description="Required: a unique key per logical request; replays return the stored response.",
        max_length=120,
    ),
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
):
    guard = IdempotencyGuard(db, merchant.id, request, payload.model_dump(mode="json"), required=True)
    if replay := guard.begin():
        return replay
    try:
        payout = payouts.create_payout(db, merchant, payload)
        body = envelope(PayoutOut, payout)
        webhooks.emit(db, merchant.id, "payout.created", body["data"], background)
    except Exception:
        guard.abandon()
        raise
    guard.save(status.HTTP_201_CREATED, body)
    return body


@router.get("", response_model=Page[PayoutOut], summary="List payouts")
def list_payouts(
    pagination: Pagination = Depends(),
    status_filter: str | None = Query(default=None, alias="status"),
    wallet_id: str | None = None,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    base = select(Payout).where(Payout.merchant_id == merchant.id)
    if status_filter:
        base = base.where(Payout.status == status_filter)
    if wallet_id:
        base = base.where(Payout.wallet_id == wallet_id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(Payout.created_at.desc()).limit(pagination.limit).offset(pagination.offset)
    ).all()
    return page(PayoutOut, items, total, pagination)


@router.get("/{payout_id}", response_model=Envelope[PayoutOut], summary="Get a payout")
def get_payout(
    payout_id: str, merchant: Merchant = Depends(get_current_merchant), db: Session = Depends(get_db)
) -> dict:
    return envelope(PayoutOut, payouts.get_payout(db, merchant, payout_id))


@router.post(
    "/{payout_id}/cancel",
    response_model=Envelope[PayoutOut],
    summary="Cancel a payout that is still processing",
)
def cancel_payout(
    payout_id: str,
    background: BackgroundTasks,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    payout = payouts.cancel_payout(db, merchant, payout_id)
    body = envelope(PayoutOut, payout)
    webhooks.emit(db, merchant.id, "payout.cancelled", body["data"], background)
    return body
