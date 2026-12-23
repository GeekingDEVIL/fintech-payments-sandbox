from fastapi import APIRouter, BackgroundTasks, Depends, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import get_current_merchant
from app.config import get_settings
from app.database import get_db
from app.errors import NotFound, UnprocessableEntity
from app.ids import new_id, new_webhook_secret
from app.models import Merchant, WebhookDelivery, WebhookEndpoint, WebhookEvent
from app.routers.common import MERCHANT_ERRORS, Pagination, envelope, merchant_dependencies, page
from app.schemas import (
    Envelope,
    Page,
    WebhookCreate,
    WebhookDeliveryOut,
    WebhookEventOut,
    WebhookOut,
    WebhookWithSecret,
)
from app.services import webhooks

router = APIRouter(
    prefix="/v1", tags=["webhooks"], dependencies=merchant_dependencies, responses=MERCHANT_ERRORS
)


@router.get("/webhook-event-types", summary="Event types you can subscribe to")
def event_types() -> dict:
    return {"data": list(webhooks.EVENT_TYPES)}


@router.post(
    "/webhooks",
    response_model=Envelope[WebhookWithSecret],
    status_code=status.HTTP_201_CREATED,
    summary="Register a webhook endpoint (secret shown once)",
)
def create_webhook(
    payload: WebhookCreate, merchant: Merchant = Depends(get_current_merchant), db: Session = Depends(get_db)
) -> dict:
    unknown = [e for e in payload.events if e != "*" and e not in webhooks.EVENT_TYPES]
    if unknown:
        raise UnprocessableEntity("unknown_event_type", "Unknown event types", {"unknown": unknown})
    problem = webhooks.webhook_url_problem(payload.url, get_settings().webhook_allow_private_urls)
    if problem:
        raise UnprocessableEntity(
            "webhook_url_not_allowed", f"Webhook URL not allowed: {problem}", {"url": payload.url}
        )
    endpoint = WebhookEndpoint(
        id=new_id("whk"),
        merchant_id=merchant.id,
        url=payload.url,
        secret=new_webhook_secret(),
        events=payload.events,
        description=payload.description,
    )
    db.add(endpoint)
    db.commit()
    db.refresh(endpoint)
    return envelope(WebhookWithSecret, endpoint)


@router.get("/webhooks", response_model=Page[WebhookOut], summary="List webhook endpoints")
def list_webhooks(
    pagination: Pagination = Depends(),
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    base = select(WebhookEndpoint).where(WebhookEndpoint.merchant_id == merchant.id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(WebhookEndpoint.created_at).limit(pagination.limit).offset(pagination.offset)
    ).all()
    return page(WebhookOut, items, total, pagination)


@router.get("/webhooks/{endpoint_id}", response_model=Envelope[WebhookOut], summary="Get a webhook endpoint")
def get_webhook(
    endpoint_id: str, merchant: Merchant = Depends(get_current_merchant), db: Session = Depends(get_db)
) -> dict:
    return envelope(WebhookOut, webhooks.get_endpoint(db, merchant, endpoint_id))


@router.delete(
    "/webhooks/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a webhook endpoint"
)
def delete_webhook(
    endpoint_id: str, merchant: Merchant = Depends(get_current_merchant), db: Session = Depends(get_db)
) -> None:
    endpoint = webhooks.get_endpoint(db, merchant, endpoint_id)
    endpoint.active = False
    db.commit()


@router.post(
    "/webhooks/{endpoint_id}/test",
    response_model=Envelope[WebhookEventOut],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send a webhook.test event",
)
def test_webhook(
    endpoint_id: str,
    background: BackgroundTasks,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    endpoint = webhooks.get_endpoint(db, merchant, endpoint_id)
    event = webhooks.emit(
        db,
        merchant.id,
        "webhook.test",
        {"endpoint_id": endpoint.id, "message": "Hello from the sandbox"},
        background,
    )
    return envelope(WebhookEventOut, event)


@router.get(
    "/webhooks/{endpoint_id}/deliveries",
    response_model=Page[WebhookDeliveryOut],
    summary="Delivery attempts for an endpoint",
)
def list_deliveries(
    endpoint_id: str,
    pagination: Pagination = Depends(),
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    webhooks.get_endpoint(db, merchant, endpoint_id)
    base = select(WebhookDelivery).where(WebhookDelivery.endpoint_id == endpoint_id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(WebhookDelivery.created_at.desc()).limit(pagination.limit).offset(pagination.offset)
    ).all()
    return page(WebhookDeliveryOut, items, total, pagination)


@router.get(
    "/webhook-events", response_model=Page[WebhookEventOut], summary="Events emitted for this merchant"
)
def list_events(
    pagination: Pagination = Depends(),
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    base = select(WebhookEvent).where(WebhookEvent.merchant_id == merchant.id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(WebhookEvent.created_at.desc()).limit(pagination.limit).offset(pagination.offset)
    ).all()
    return page(WebhookEventOut, items, total, pagination)


@router.post(
    "/webhook-deliveries/{delivery_id}/retry",
    response_model=Envelope[WebhookDeliveryOut],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a delivery now",
)
def retry_delivery(
    delivery_id: str,
    background: BackgroundTasks,
    merchant: Merchant = Depends(get_current_merchant),
    db: Session = Depends(get_db),
) -> dict:
    delivery = db.get(WebhookDelivery, delivery_id)
    if delivery is None:
        raise NotFound("webhook delivery", delivery_id)
    webhooks.get_endpoint(db, merchant, delivery.endpoint_id)  # ownership check
    retry = webhooks.manual_retry(db, delivery, background)
    return envelope(WebhookDeliveryOut, retry)
