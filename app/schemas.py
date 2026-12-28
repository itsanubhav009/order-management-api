import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    model_validator,
)

from app.models import Order, OrderStatus

# Trimmed, not empty, and free of NUL characters, which Postgres cannot store as text.
Text = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00]+$"),
]

# Always two decimals, so "1499" and "1499.00" are stored, returned and hashed alike.
Money = Annotated[Decimal, AfterValidator(lambda value: value.quantize(Decimal("0.01")))]

# Postgres returns times in the server's timezone. Always answer in UTC.
UtcDatetime = Annotated[datetime, AfterValidator(lambda value: value.astimezone(UTC))]


class RequestModel(BaseModel):
    # Reject unknown fields, so a typo is an error instead of being silently ignored.
    model_config = ConfigDict(extra="forbid")


class CustomerIn(RequestModel):
    name: Text = Field(examples=["Asha Verma"])
    email: EmailStr = Field(examples=["asha@example.com"])


class OrderItemIn(RequestModel):
    product: Text = Field(examples=["Silk scarf"])
    quantity: int = Field(ge=1, le=10_000, examples=[2])
    price: Money = Field(
        ge=0,
        le=1_000_000,
        decimal_places=2,
        description="Price of one unit. Send it as a string to keep it exact.",
        examples=["1499.00"],
    )


Items = Annotated[list[OrderItemIn], Field(min_length=1, max_length=100)]


class OrderCreate(RequestModel):
    customer: CustomerIn
    items: Items


class OrderUpdate(RequestModel):
    """Send only the fields to change. `items` replaces the whole list."""

    customer: CustomerIn | None = None
    items: Items | None = None
    status: Literal["paid", "shipped"] | None = Field(
        default=None, description="To cancel, use POST /orders/{order_id}/cancel."
    )

    @model_validator(mode="after")
    def check_something_to_change(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Send at least one of: customer, items, status")
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class CustomerOut(BaseModel):
    name: str
    email: str


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    product: str
    quantity: int
    price: Decimal


class OrderOut(BaseModel):
    id: uuid.UUID
    status: OrderStatus
    customer: CustomerOut
    items: list[OrderItemOut]
    total: Decimal
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @classmethod
    def from_order(cls, order: Order) -> Self:
        return cls(
            id=order.id,
            status=OrderStatus(order.status),
            customer=CustomerOut(name=order.customer_name, email=order.customer_email),
            items=[OrderItemOut.model_validate(item) for item in order.items],
            total=order.total,
            created_at=order.created_at,
            updated_at=order.updated_at,
        )


class OrderList(BaseModel):
    data: list[OrderOut]
    total: int
    limit: int
    offset: int


class ErrorDetail(BaseModel):
    field: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail]


class ErrorResponse(BaseModel):
    error: ErrorBody
