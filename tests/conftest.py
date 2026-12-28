import os

# Set before the app is imported, because it reads its settings on import.
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://localhost/order_api_test"
)
os.environ["API_KEY"] = "test-key-0123456789abcdef"
os.environ["RATE_LIMIT_WRITES"] = "1000"
os.environ["RATE_LIMIT_WINDOW_SECONDS"] = "60"
os.environ["TRUST_PROXY_HEADERS"] = "false"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import engine
from app.main import app
from app.models import Base

AUTH = {"X-API-Key": os.environ["API_KEY"]}


@pytest.fixture(scope="session", autouse=True)
def tables():
    # The tests delete all rows, so refuse to run against anything but a test database.
    assert "test" in (engine.url.database or ""), "TEST_DATABASE_URL must name a test database"
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


@pytest.fixture(autouse=True)
def empty_tables(tables):
    with engine.begin() as connection:
        names = ", ".join(Base.metadata.tables)
        connection.execute(text(f"TRUNCATE {names} CASCADE"))


@pytest.fixture
def client():
    """Sends no API key."""
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def auth_client():
    """Sends a valid API key."""
    return TestClient(app, headers=AUTH, raise_server_exceptions=False)


@pytest.fixture
def order_body():
    return {
        "customer": {"name": "Asha Verma", "email": "asha@example.com"},
        "items": [
            {"product": "Silk scarf", "quantity": 2, "price": "1499.00"},
            {"product": "Linen shirt", "quantity": 1, "price": "2250.50"},
        ],
    }


@pytest.fixture
def order(auth_client, order_body):
    response = auth_client.post("/orders", json=order_body)
    assert response.status_code == 201
    return response.json()
