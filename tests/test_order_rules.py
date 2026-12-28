"""Pure unit tests: no HTTP and no queries."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.errors import ApiError
from app.models import Order, OrderItem, OrderStatus
from app.schemas import OrderCreate
from app.service import change_status, request_hash

ALLOWED = {
    ("pending", "paid"),
    ("pending", "cancelled"),
    ("paid", "shipped"),
    ("paid", "cancelled"),
}


@pytest.mark.parametrize("current", list(OrderStatus))
@pytest.mark.parametrize("new", list(OrderStatus))
def test_every_status_change(current, new):
    order = Order(status=current)
    if current == new:
        change_status(order, new)
        assert order.updated_at is None, "a repeated request must not touch the order"
    elif (current, new) in ALLOWED:
        change_status(order, new)
        assert order.status == new
        assert order.updated_at is not None
    else:
        with pytest.raises(ApiError) as error:
            change_status(order, new)
        assert error.value.status == 409
        assert order.status == current


def test_total_is_exact():
    items = [
        OrderItem(product="a", quantity=3, price=Decimal("0.10")),
        OrderItem(product="b", quantity=1, price=Decimal("0.20")),
    ]
    assert Order(items=items).total == Decimal("0.50")  # Floats give 0.5000000000000001.


def test_request_hash_ignores_formatting_but_not_content(order_body):
    original = request_hash(OrderCreate.model_validate(order_body))

    order_body["items"][0]["price"] = "1499"
    reordered = dict(reversed(order_body.items()))
    assert request_hash(OrderCreate.model_validate(reordered)) == original

    order_body["items"][0]["quantity"] = 3
    assert request_hash(OrderCreate.model_validate(order_body)) != original


@pytest.mark.parametrize("price", ["-1", "1.999", "NaN", "Infinity", "1000000.01", "abc"])
def test_bad_prices_are_rejected(order_body, price):
    order_body["items"][0]["price"] = price
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(order_body)
