import csv
import io
from collections.abc import Iterator
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import get_current_merchant
from app.database import get_db
from app.models import LedgerEntry, Merchant
from app.routers.common import MERCHANT_ERRORS, Pagination, merchant_dependencies, page
from app.schemas import IsoDateTime, LedgerEntryOut, Page

router = APIRouter(
    prefix="/v1", tags=["transactions"], dependencies=merchant_dependencies, responses=MERCHANT_ERRORS
)


def _query(
    merchant_id: str, wallet_id: str | None, type_: str | None, from_: datetime | None, to: datetime | None
):
    stmt = select(LedgerEntry).where(LedgerEntry.merchant_id == merchant_id)
    if wallet_id:
        stmt = stmt.where(LedgerEntry.wallet_id == wallet_id)
    if type_:
        stmt = stmt.where(LedgerEntry.type == type_)
    if from_:
        stmt = stmt.where(LedgerEntry.created_at >= from_)
    if to:
        stmt = stmt.where(LedgerEntry.created_at <= to)
    return stmt


@router.get(
    "/transactions", response_model=Page[LedgerEntryOut], summary="Ledger entries (every balance change)"
)
def list_transactions(
    pagination: Pagination = Depends(),
    wallet_id: str | None = None,
    type: str | None = Query(default=None, alias="type"),  # noqa: A002
    from_: IsoDateTime | None = Query(default=None, alias="from"),
    to: IsoDateTime | None = None,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    base = _query(merchant.id, wallet_id, type, from_, to)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(LedgerEntry.created_at.desc()).limit(pagination.limit).offset(pagination.offset)
    ).all()
    return page(LedgerEntryOut, items, total, pagination)


@router.get(
    "/reports/transactions.csv",
    summary="Transaction report as CSV",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV report"}},
)
def transactions_csv(
    wallet_id: str | None = None,
    from_: IsoDateTime | None = Query(default=None, alias="from"),
    to: IsoDateTime | None = None,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    rows = db.scalars(_query(merchant.id, wallet_id, None, from_, to).order_by(LedgerEntry.created_at)).all()

    def generate() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "id",
                "created_at",
                "wallet_id",
                "currency",
                "type",
                "amount",
                "balance_after",
                "reference_type",
                "reference_id",
                "description",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r.id,
                    r.created_at.isoformat(),
                    r.wallet_id,
                    r.currency,
                    r.type,
                    f"{r.amount:f}",
                    f"{r.balance_after:f}",
                    r.reference_type,
                    r.reference_id,
                    r.description or "",
                ]
            )
        yield buffer.getvalue()

    filename = f"transactions-{merchant.id}.csv"
    return StreamingResponse(
        generate(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
