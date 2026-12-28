"""Order rules and database work. Knows nothing about HTTP beyond which error to raise."""

import hashlib
import json
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import IdempotencyKey, Order, OrderItem, OrderStatus, utcnow
from app.schemas import OrderCreate, OrderItemIn, OrderUpdate

ALLOWED_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.PENDING: {OrderStatus.PAID, OrderStatus.CANCELLED},
    OrderStatus.PAID: {OrderStatus.SHIPPED, OrderStatus.CANCELLED},
    OrderStatus.SHIPPED: set(),
    OrderStatus.CANCELLED: set(),
}


def change_status(order: Order, new_status: OrderStatus) -> None:
    current = OrderStatus(order.status)
    if new_status == current:
        return  # Already there. This makes a repeated request harmless.
    if new_status not in ALLOWED_TRANSITIONS[current]:
        raise ApiError(
            409, "invalid_status_change", f"A {current} order cannot become {new_status}."
        )
    order.status = new_status
    order.updated_at = utcnow()


def request_hash(payload: OrderCreate) -> str:
    """Fingerprint of a validated request; key order and whitespace do not matter."""
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def create_order(
    session: Session, payload: OrderCreate, idempotency_key: str | None = None
) -> tuple[Order, bool]:
    """Create an order. Returns (order, replayed)."""
    order_id = uuid.uuid4()

    if idempotency_key is not None:
        # Claim the key and save the order in one transaction. If two requests race,
        # the second waits on this insert until the first commits, then sees a conflict.
        # If the first rolls back, its claim goes too and the second one proceeds.
        claimed = session.scalar(
            insert(IdempotencyKey)
            .values(key=idempotency_key, request_hash=request_hash(payload), order_id=order_id)
            .on_conflict_do_nothing()
            .returning(IdempotencyKey.key)
        )
        if claimed is None:
            return find_replayed_order(session, payload, idempotency_key), True

    now = utcnow()
    order = Order(
        id=order_id,
        created_at=now,
        updated_at=now,
        customer_name=payload.customer.name,
        customer_email=payload.customer.email,
        items=build_items(payload.items),
    )
    session.add(order)
    session.commit()
    return order, False


def find_replayed_order(session: Session, payload: OrderCreate, idempotency_key: str) -> Order:
    saved = session.get_one(IdempotencyKey, idempotency_key)
    if saved.request_hash != request_hash(payload):
        raise ApiError(
            422,
            "idempotency_key_reused",
            "This Idempotency-Key was already used with a different request body.",
        )
    return get_order(session, saved.order_id)


def get_order(session: Session, order_id: uuid.UUID, *, for_update: bool = False) -> Order:
    order = session.get(Order, order_id, with_for_update=for_update or None)
    if order is None:
        raise ApiError(404, "order_not_found", f"No order with id {order_id}.")
    return order


def list_orders(
    session: Session, status: OrderStatus | None, limit: int, offset: int
) -> tuple[list[Order], int]:
    query = select(Order)
    if status is not None:
        query = query.where(Order.status == status)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    page = query.order_by(Order.created_at.desc(), Order.id.desc()).limit(limit).offset(offset)
    return list(session.scalars(page)), total


def update_order(session: Session, order_id: uuid.UUID, payload: OrderUpdate) -> Order:
    # Lock the row, so a status cannot change between checking it and saving.
    order = get_order(session, order_id, for_update=True)

    if payload.customer is not None or payload.items is not None:
        if order.status != OrderStatus.PENDING:
            raise ApiError(
                409,
                "order_not_editable",
                f"Customer and items can only change while pending; this order is {order.status}.",
            )
        if payload.customer is not None:
            order.customer_name = payload.customer.name
            order.customer_email = payload.customer.email
        if payload.items is not None:
            order.items = build_items(payload.items)
        order.updated_at = utcnow()

    if payload.status is not None:
        change_status(order, OrderStatus(payload.status))

    session.commit()
    return order


def cancel_order(session: Session, order_id: uuid.UUID) -> Order:
    order = get_order(session, order_id, for_update=True)
    change_status(order, OrderStatus.CANCELLED)
    session.commit()
    return order


def build_items(items: list[OrderItemIn]) -> list[OrderItem]:
    return [
        OrderItem(product=item.product, quantity=item.quantity, price=item.price) for item in items
    ]
