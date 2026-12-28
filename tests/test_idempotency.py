from concurrent.futures import ThreadPoolExecutor

from app import service

KEY = {"Idempotency-Key": "checkout-42"}


def order_count(auth_client):
    return auth_client.get("/orders").json()["total"]


def test_same_key_returns_the_same_order(auth_client, order_body):
    first = auth_client.post("/orders", json=order_body, headers=KEY)
    second = auth_client.post("/orders", json=order_body, headers=KEY)
    assert first.status_code == second.status_code == 201
    assert second.json() == first.json()
    assert "Idempotent-Replayed" not in first.headers
    assert second.headers["Idempotent-Replayed"] == "true"
    assert order_count(auth_client) == 1


def test_same_key_with_a_different_body_is_rejected(auth_client, order_body):
    auth_client.post("/orders", json=order_body, headers=KEY)
    order_body["items"][0]["quantity"] = 5
    response = auth_client.post("/orders", json=order_body, headers=KEY)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "idempotency_key_reused"
    assert order_count(auth_client) == 1


def test_different_keys_and_no_key_create_separate_orders(auth_client, order_body):
    for headers in ({"Idempotency-Key": "a"}, {"Idempotency-Key": "b"}, {}, {}):
        auth_client.post("/orders", json=order_body, headers=headers)
    assert order_count(auth_client) == 4


def test_simultaneous_requests_create_one_order(auth_client, order_body):
    with ThreadPoolExecutor(8) as pool:
        futures = [
            pool.submit(auth_client.post, "/orders", json=order_body, headers=KEY)
            for _ in range(16)
        ]
    responses = [future.result() for future in futures]
    assert {response.status_code for response in responses} == {201}
    assert len({response.json()["id"] for response in responses}) == 1
    assert sum("Idempotent-Replayed" not in response.headers for response in responses) == 1
    assert order_count(auth_client) == 1


def test_key_is_free_again_if_saving_the_order_fails(auth_client, order_body, monkeypatch):
    def fail(_items):
        raise RuntimeError("simulated crash after the key was claimed")

    with monkeypatch.context() as patch:
        patch.setattr(service, "build_items", fail)
        crashed = auth_client.post("/orders", json=order_body, headers=KEY)
    assert crashed.status_code == 500
    assert crashed.json()["error"]["code"] == "internal_error"

    retried = auth_client.post("/orders", json=order_body, headers=KEY)
    assert retried.status_code == 201
    assert "Idempotent-Replayed" not in retried.headers
    assert order_count(auth_client) == 1
