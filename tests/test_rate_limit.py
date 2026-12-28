import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import RateLimitCounter
from app.rate_limit import count_request

LIMIT = 3
START = 1_800_000_000  # A multiple of 60, so it is the start of a window.


@pytest.fixture
def clock(monkeypatch):
    """A clock the test moves by hand, with the limit turned down to 3."""

    class Clock:
        now = START

    monkeypatch.setattr(time, "time", lambda: Clock.now)
    monkeypatch.setattr(get_settings(), "rate_limit_writes", LIMIT)
    return Clock


def test_limit_then_recovery_in_the_next_window(auth_client, order_body, clock):
    clock.now = START + 15
    for remaining in (2, 1, 0):
        response = auth_client.post("/orders", json=order_body)
        assert response.status_code == 201
        assert response.headers["X-RateLimit-Remaining"] == str(remaining)

    blocked = auth_client.post("/orders", json=order_body)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert blocked.headers["Retry-After"] == "45"
    assert auth_client.get("/orders").json()["total"] == LIMIT, "reads are not limited"

    clock.now = START + 60
    assert auth_client.post("/orders", json=order_body).status_code == 201
    with SessionLocal() as session:
        rows = session.scalars(select(RateLimitCounter)).all()
    assert [row.window_start for row in rows] == [START + 60], "old windows are cleaned up"


def test_failed_writes_count_but_unauthenticated_ones_do_not(
    client, auth_client, order_body, clock
):
    for _ in range(LIMIT + 1):
        assert client.post("/orders", json=order_body).status_code == 401
    for _ in range(LIMIT):
        assert auth_client.post("/orders", json={}).status_code == 422
    assert auth_client.post("/orders", json=order_body).status_code == 429


def test_forwarded_address_is_used_only_when_trusted(auth_client, order_body, clock, monkeypatch):
    def post_from(address):
        headers = {"X-Forwarded-For": address}
        return auth_client.post("/orders", json=order_body, headers=headers).status_code

    # Untrusted: inventing addresses does not get round the limit.
    assert [post_from(f"10.0.0.{n}") for n in range(4)] == [201, 201, 201, 429]

    # Trusted: each address has its own allowance.
    monkeypatch.setattr(get_settings(), "trust_proxy_headers", True)
    assert [post_from("10.0.0.1") for _ in range(4)] == [201, 201, 201, 429]
    assert post_from("10.0.0.2") == 201


def test_simultaneous_requests_are_all_counted():
    with ThreadPoolExecutor(8) as pool:
        counts = list(pool.map(lambda _: count_request("client", START), range(40)))
    assert sorted(counts) == list(range(1, 41))
