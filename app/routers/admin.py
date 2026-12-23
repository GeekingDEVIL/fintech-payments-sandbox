from fastapi import APIRouter, Depends, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import hash_key, require_admin
from app.database import get_db
from app.errors import Conflict, NotFound
from app.ids import new_api_key, new_id
from app.models import Merchant
from app.routers.common import ADMIN_ERRORS, Pagination, envelope, page
from app.schemas import Envelope, MerchantCreate, MerchantOut, MerchantWithKey, Page

router = APIRouter(
    prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)], responses=ADMIN_ERRORS
)


@router.post(
    "/merchants",
    response_model=Envelope[MerchantWithKey],
    status_code=status.HTTP_201_CREATED,
    summary="Create a merchant and issue its API key",
)
def create_merchant(payload: MerchantCreate, db: Session = Depends(get_db)) -> dict:
    if db.scalar(select(Merchant).where(Merchant.email == payload.email)):
        raise Conflict("merchant_exists", f"A merchant with email {payload.email} already exists")
    api_key = new_api_key()
    merchant = Merchant(
        id=new_id("mch"), name=payload.name, email=payload.email, api_key_hash=hash_key(api_key)
    )
    db.add(merchant)
    db.commit()
    db.refresh(merchant)
    return envelope(MerchantWithKey, {**merchant.__dict__, "api_key": api_key})


@router.get("/merchants", response_model=Page[MerchantOut], summary="List merchants")
def list_merchants(pagination: Pagination = Depends(), db: Session = Depends(get_db)) -> dict:
    total = db.scalar(select(func.count()).select_from(Merchant)) or 0
    items = db.scalars(
        select(Merchant)
        .order_by(Merchant.created_at.desc())
        .limit(pagination.limit)
        .offset(pagination.offset)
    ).all()
    return page(MerchantOut, items, total, pagination)


@router.post(
    "/merchants/{merchant_id}/rotate-key",
    response_model=Envelope[MerchantWithKey],
    summary="Rotate a merchant API key",
)
def rotate_key(merchant_id: str, db: Session = Depends(get_db)) -> dict:
    merchant = db.get(Merchant, merchant_id)
    if merchant is None:
        raise NotFound("merchant", merchant_id)
    api_key = new_api_key()
    merchant.api_key_hash = hash_key(api_key)
    db.commit()
    return envelope(MerchantWithKey, {**merchant.__dict__, "api_key": api_key})
