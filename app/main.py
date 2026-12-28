import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import service
from app.db import get_session
from app.errors import register_error_handlers
from app.models import OrderStatus
from app.rate_limit import limit_writes
from app.schemas import ErrorResponse, OrderCreate, OrderList, OrderOut, OrderUpdate
from app.security import require_api_key

app = FastAPI(
    title="Order Management API",
    version="1.0.0",
    description=(
        "Create, read, update and cancel orders.\n\n"
        "Writes and the order list need an API key: click **Authorize** and paste it. "
        "Writes are rate limited per client address."
    ),
)
register_error_handlers(app)

SessionDep = Annotated[Session, Depends(get_session)]


def errors(*statuses: int) -> dict[int | str, dict]:
    """Document the error responses of an endpoint in Swagger."""
    return {status: {"model": ErrorResponse} for status in statuses}


reads = APIRouter(tags=["orders"])
# Everything on this router needs an API key and counts towards the rate limit.
writes = APIRouter(
    tags=["orders"], dependencies=[Depends(limit_writes)], responses=errors(401, 422, 429)
)


@writes.post("/orders", status_code=201, summary="Create an order")
def create_order(
    payload: OrderCreate,
    response: Response,
    session: SessionDep,
    idempotency_key: Annotated[
        str | None,
        Header(
            min_length=1,
            max_length=255,
            description="Optional. Repeating a request with the same key returns the same order.",
        ),
    ] = None,
) -> OrderOut:
    order, replayed = service.create_order(session, payload, idempotency_key)
    response.headers["Location"] = f"/orders/{order.id}"
    if replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return OrderOut.from_order(order)


@reads.get(
    "/orders",
    summary="List orders, newest first",
    dependencies=[Depends(require_api_key)],
    responses=errors(401, 422),
)
def list_orders(
    session: SessionDep,
    status: OrderStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> OrderList:
    orders, total = service.list_orders(session, status, limit, offset)
    data = [OrderOut.from_order(order) for order in orders]
    return OrderList(data=data, total=total, limit=limit, offset=offset)


@reads.get("/orders/{order_id}", summary="Get one order", responses=errors(404, 422))
def get_order(order_id: uuid.UUID, session: SessionDep) -> OrderOut:
    return OrderOut.from_order(service.get_order(session, order_id))


@writes.patch("/orders/{order_id}", summary="Update an order", responses=errors(404, 409))
def update_order(order_id: uuid.UUID, payload: OrderUpdate, session: SessionDep) -> OrderOut:
    return OrderOut.from_order(service.update_order(session, order_id, payload))


@writes.post("/orders/{order_id}/cancel", summary="Cancel an order", responses=errors(404, 409))
def cancel_order(order_id: uuid.UUID, session: SessionDep) -> OrderOut:
    return OrderOut.from_order(service.cancel_order(session, order_id))


app.include_router(writes)
app.include_router(reads)


@app.get("/health", tags=["system"], summary="Check the API and its database")
def health(session: SessionDep) -> dict[str, str]:
    session.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/docs")
