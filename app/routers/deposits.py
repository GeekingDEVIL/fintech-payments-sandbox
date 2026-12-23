from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import get_current_merchant
from app.database import get_db
from app.idempotency import IdempotencyGuard
from app.models import Deposit, Merchant
from app.routers.common import MERCHANT_ERRORS, Pagination, envelope, merchant_dependencies, page
from app.schemas import DepositCreate, DepositOut, Envelope, Page
from app.services import deposits, webhooks

router = APIRouter(
    prefix="/v1/deposits", tags=["deposits"], dependencies=merchant_dependencies, responses=MERCHANT_ERRORS
)


@router.post(
    "",
    response_model=Envelope[DepositOut],
    status_code=status.HTTP_201_CREATED,
    summary="Create a deposit intent (returns an address)",
)
def create_deposit(
    payload: DepositCreate,
    request: Request,
    background: BackgroundTasks,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        examples=["7c9e6679-7425-40de-944b-e07fc1f90ae7"],
        min_length=1,
        description="Optional: replays return the stored response.",
        max_length=120,
    ),
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
):
    guard = IdempotencyGuard(db, merchant.id, request, payload.model_dump(mode="json"), required=False)
    if replay := guard.begin():
        return replay
    try:
        deposit = deposits.create_deposit(db, merchant, payload)
        body = envelope(DepositOut, deposit)
        webhooks.emit(db, merchant.id, "deposit.created", body["data"], background)
    except Exception:
        guard.abandon()
        raise
    guard.save(status.HTTP_201_CREATED, body)
    return body


@router.get("", response_model=Page[DepositOut], summary="List deposits")
def list_deposits(
    pagination: Pagination = Depends(),
    status_filter: str | None = Query(default=None, alias="status"),
    wallet_id: str | None = None,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    base = select(Deposit).where(Deposit.merchant_id == merchant.id)
    if status_filter:
        base = base.where(Deposit.status == status_filter)
    if wallet_id:
        base = base.where(Deposit.wallet_id == wallet_id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(Deposit.created_at.desc()).limit(pagination.limit).offset(pagination.offset)
    ).all()
    return page(DepositOut, items, total, pagination)


@router.get("/{deposit_id}", response_model=Envelope[DepositOut], summary="Get a deposit")
def get_deposit(
    deposit_id: str, merchant: Merchant = Depends(get_current_merchant), db: Session = Depends(get_db)
) -> dict:
    return envelope(DepositOut, deposits.get_deposit(db, merchant, deposit_id))
