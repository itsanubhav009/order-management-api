import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest


def error_code(response):
    return response.json()["error"]["code"]


# Create and read


def test_create_then_read(client, auth_client, order_body):
    created = auth_client.post("/orders", json=order_body)
    assert created.status_code == 201
    body = created.json()
    assert body["status"] == "pending"
    assert body["customer"] == order_body["customer"]
    assert body["items"] == order_body["items"]
    assert body["total"] == "5248.50"
    assert body["created_at"] == body["updated_at"]

    fetched = client.get(created.headers["Location"])
    assert fetched.status_code == 200
    assert fetched.json() == body


def test_price_has_the_same_format_everywhere(client, auth_client, order_body):
    order_body["items"] = [{"product": "Belt", "quantity": 1, "price": "5"}]
    created = auth_client.post("/orders", json=order_body).json()
    assert created["items"][0]["price"] == "5.00"
    assert client.get(f"/orders/{created['id']}").json() == created


def test_unknown_order_is_404(client, auth_client):
    path = f"/orders/{uuid.uuid4()}"
    responses = [
        client.get(path),
        auth_client.patch(path, json={"status": "paid"}),
        auth_client.post(f"{path}/cancel"),
    ]
    for response in responses:
        assert response.status_code == 404
        assert error_code(response) == "order_not_found"


def test_list_filters_and_pages(auth_client, order_body):
    ids = [auth_client.post("/orders", json=order_body).json()["id"] for _ in range(3)]
    auth_client.post(f"/orders/{ids[0]}/cancel")

    page = auth_client.get("/orders", params={"limit": 2}).json()
    assert [order["id"] for order in page["data"]] == [ids[2], ids[1]]
    assert page["total"] == 3

    cancelled = auth_client.get("/orders", params={"status": "cancelled"}).json()
    assert [order["id"] for order in cancelled["data"]] == [ids[0]]
    assert cancelled["total"] == 1


# Update and cancel


def test_update_replaces_items_and_recalculates_total(client, auth_client, order):
    items = [{"product": "Wool coat", "quantity": 1, "price": "9000.00"}]
    response = auth_client.patch(f"/orders/{order['id']}", json={"items": items})
    assert response.status_code == 200
    updated = response.json()
    assert updated["items"] == items
    assert updated["total"] == "9000.00"
    assert updated["customer"] == order["customer"]
    assert updated["updated_at"] > order["updated_at"]
    assert client.get(f"/orders/{order['id']}").json() == updated


def test_paid_order_contents_are_frozen(client, auth_client, order, order_body):
    path = f"/orders/{order['id']}"
    paid = auth_client.patch(path, json={"status": "paid"}).json()
    assert paid["status"] == "paid"

    # The status change alone would be allowed, but the whole request must fail together.
    response = auth_client.patch(
        path, json={"status": "shipped", "customer": order_body["customer"]}
    )
    assert response.status_code == 409
    assert error_code(response) == "order_not_editable"
    assert client.get(path).json() == paid


def test_cancel_and_repeat(auth_client, order):
    first = auth_client.post(f"/orders/{order['id']}/cancel")
    second = auth_client.post(f"/orders/{order['id']}/cancel")
    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == "cancelled"
    assert second.json() == first.json()


def test_shipped_order_cannot_be_cancelled(auth_client, order):
    path = f"/orders/{order['id']}"
    auth_client.patch(path, json={"status": "paid"})
    auth_client.patch(path, json={"status": "shipped"})
    response = auth_client.post(f"{path}/cancel")
    assert response.status_code == 409
    assert error_code(response) == "invalid_status_change"


def test_ship_and_cancel_race_has_one_winner(auth_client, order_body):
    for _ in range(10):
        order_id = auth_client.post("/orders", json=order_body).json()["id"]
        path = f"/orders/{order_id}"
        auth_client.patch(path, json={"status": "paid"})
        with ThreadPoolExecutor(2) as pool:
            ship = pool.submit(auth_client.patch, path, json={"status": "shipped"})
            cancel = pool.submit(auth_client.post, f"{path}/cancel")
        assert sorted([ship.result().status_code, cancel.result().status_code]) == [200, 409]


# Validation


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"items": []}, "body.items"),
        ({"items": [{"product": "x", "quantity": 0, "price": "1"}]}, "body.items.0.quantity"),
        ({"items": [{"product": "x", "quantity": 1, "price": "-1"}]}, "body.items.0.price"),
        ({"items": [{"product": "  ", "quantity": 1, "price": "1"}]}, "body.items.0.product"),
        ({"items": [{"product": "a\0b", "quantity": 1, "price": "1"}]}, "body.items.0.product"),
        ({"customer": {"name": "A", "email": "nope"}}, "body.customer.email"),
        ({"customer": None}, "body.customer"),
        ({"status": "paid"}, "body.status"),  # Clients cannot choose the first status.
    ],
)
def test_invalid_create_names_the_field(auth_client, order_body, change, field):
    response = auth_client.post("/orders", json=order_body | change)
    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    assert field in [detail["field"] for detail in response.json()["error"]["details"]]


@pytest.mark.parametrize(
    "body", [{}, {"items": None}, {"items": []}, {"status": "cancelled"}, {"colour": "red"}]
)
def test_invalid_update(auth_client, order, body):
    response = auth_client.patch(f"/orders/{order['id']}", json=body)
    assert response.status_code == 422
    assert error_code(response) == "validation_error"


def test_framework_errors_use_the_same_format(client, auth_client):
    malformed = auth_client.post(
        "/orders", content="{oops", headers={"Content-Type": "application/json"}
    )
    assert (malformed.status_code, error_code(malformed)) == (422, "validation_error")
    bad_id = client.get("/orders/not-a-uuid")
    assert (bad_id.status_code, error_code(bad_id)) == (422, "validation_error")
    missing = client.get("/nope")
    assert (missing.status_code, error_code(missing)) == (404, "not_found")
    wrong_method = client.delete("/orders")
    assert (wrong_method.status_code, error_code(wrong_method)) == (405, "method_not_allowed")


# Authentication


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}, {"X-API-Key": ""}])
def test_protected_endpoints_need_the_key(client, order, order_body, headers):
    path = f"/orders/{order['id']}"
    responses = [
        client.post("/orders", json=order_body, headers=headers),
        client.patch(path, json={"status": "paid"}, headers=headers),
        client.post(f"{path}/cancel", headers=headers),
        client.get("/orders", headers=headers),
    ]
    for response in responses:
        assert response.status_code == 401
        assert error_code(response) == "unauthorized"
    assert client.get(path).json() == order


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
