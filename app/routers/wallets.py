from fastapi import APIRouter, Depends, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import get_current_merchant
from app.database import get_db
from app.errors import Conflict
from app.ids import new_id
from app.models import Merchant, Wallet
from app.routers.common import MERCHANT_ERRORS, Pagination, envelope, merchant_dependencies, page
from app.schemas import Envelope, MerchantOut, Page, WalletCreate, WalletOut
from app.services import ledger

router = APIRouter(
    prefix="/v1", tags=["wallets"], dependencies=merchant_dependencies, responses=MERCHANT_ERRORS
)


@router.get(
    "/me", response_model=Envelope[MerchantOut], tags=["merchants"], summary="The merchant behind the API key"
)
def me(merchant: Merchant = Depends(get_current_merchant)) -> dict:
    return envelope(MerchantOut, merchant)


@router.post(
    "/wallets",
    response_model=Envelope[WalletOut],
    status_code=status.HTTP_201_CREATED,
    summary="Create a wallet (one per currency)",
)
def create_wallet(
    payload: WalletCreate, merchant: Merchant = Depends(get_current_merchant), db: Session = Depends(get_db)
) -> dict:
    exists = db.scalar(
        select(Wallet).where(Wallet.merchant_id == merchant.id, Wallet.currency == payload.currency)
    )
    if exists:
        raise Conflict(
            "wallet_exists", f"A {payload.currency} wallet already exists", {"wallet_id": exists.id}
        )
    wallet = Wallet(id=new_id("wal"), merchant_id=merchant.id, currency=payload.currency)
    db.add(wallet)
    db.commit()
    db.refresh(wallet)
    return envelope(WalletOut, wallet)


@router.get("/wallets", response_model=Page[WalletOut], summary="List wallets")
def list_wallets(
    pagination: Pagination = Depends(),
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    base = select(Wallet).where(Wallet.merchant_id == merchant.id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(Wallet.created_at).limit(pagination.limit).offset(pagination.offset)
    ).all()
    return page(WalletOut, items, total, pagination)


@router.get("/wallets/{wallet_id}", response_model=Envelope[WalletOut], summary="Get a wallet")
def get_wallet(
    wallet_id: str, merchant: Merchant = Depends(get_current_merchant), db: Session = Depends(get_db)
) -> dict:
    return envelope(WalletOut, ledger.get_wallet(db, merchant.id, wallet_id))
