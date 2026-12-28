"""Call every endpoint on a running API and save the real responses as a Postman collection.

BASE_URL=https://... API_KEY=... python -m scripts.build_postman
"""

import json
import os
import uuid
from pathlib import Path

import httpx

BASE_URL = os.environ["BASE_URL"].rstrip("/")
API_KEY = os.environ["API_KEY"]
OUTPUT = Path("docs/postman_collection.json")
KEPT_HEADERS = {
    "content-type",
    "date",
    "idempotent-replayed",
    "location",
    "retry-after",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
}

variables = {"order_id": "", "idempotency_key": ""}
folders: dict[str, list[dict]] = {}

ORDER = {
    "customer": {"name": "Asha Verma", "email": "asha@example.com"},
    "items": [
        {"product": "Silk scarf", "quantity": 2, "price": "1499.00"},
        {"product": "Linen shirt", "quantity": 1, "price": "2250.50"},
    ],
}


def fill(template: str) -> str:
    for name, value in variables.items():
        template = template.replace("{{" + name + "}}", value)
    return template


def script(event: str, *lines: str) -> dict:
    return {"listen": event, "script": {"type": "text/javascript", "exec": list(lines)}}


def record(
    folder: str,
    name: str,
    method: str,
    path: str,
    expect: int,
    body: dict | None = None,
    auth: bool = True,
    idempotent: bool = False,
    new_key: bool = False,
    replayed: bool = False,
) -> None:
    """Send one request to the live API, check its status and add it to the collection."""
    if new_key:
        variables["idempotency_key"] = str(uuid.uuid4())

    headers = []
    if auth:
        headers.append({"key": "X-API-Key", "value": "{{api_key}}"})
    if idempotent:
        headers.append({"key": "Idempotency-Key", "value": "{{idempotency_key}}"})
    if body is not None:
        headers.append({"key": "Content-Type", "value": "application/json"})

    live_headers = {h["key"]: fill(h["value"].replace("{{api_key}}", API_KEY)) for h in headers}
    response = httpx.request(
        method, BASE_URL + fill(path), headers=live_headers, json=body, timeout=30
    )
    print(f"{response.status_code}  {method:5} {path:28} {name}")
    assert response.status_code == expect, response.text
    assert ("idempotent-replayed" in response.headers) == replayed

    creates = path == "/orders" and expect == 201
    if creates:
        variables["order_id"] = response.json()["id"]

    request = {"method": method, "header": headers, "url": "{{base_url}}" + path}
    if body is not None:
        request["body"] = {
            "mode": "raw",
            "raw": json.dumps(body, indent=2),
            "options": {"raw": {"language": "json"}},
        }
    checks = [f"pm.test('status is {expect}', () => pm.response.to.have.status({expect}));"]
    if creates:
        checks.append("pm.collectionVariables.set('order_id', pm.response.json().id);")
    events = [script("test", *checks)]
    if new_key:
        line = "pm.collectionVariables.set('idempotency_key', pm.variables.replaceIn('{{$guid}}'));"
        events.append(script("prerequest", line))

    # The saved example shows the real URL that was called, and never the API key.
    example_request = {**request, "url": BASE_URL + fill(path)}
    example_request["header"] = [{**h, "value": fill(h["value"])} for h in headers]
    example = {
        "name": f"{response.status_code} {response.reason_phrase}".strip(),
        "originalRequest": example_request,
        "status": response.reason_phrase,
        "code": response.status_code,
        "_postman_previewlanguage": "json",
        "header": [
            {"key": key, "value": value}
            for key, value in response.headers.items()
            if key in KEPT_HEADERS
        ],
        "body": json.dumps(response.json(), indent=2),
    }
    folders.setdefault(folder, []).append(
        {"name": name, "event": events, "request": request, "response": [example]}
    )


def main() -> None:
    order = "/orders/{{order_id}}"

    f = "1. Main flow"
    record(f, "Health check", "GET", "/health", 200, auth=False)
    record(f, "Create order", "POST", "/orders", 201, ORDER, idempotent=True, new_key=True)
    record(f, "Get order (no key needed)", "GET", order, 200, auth=False)
    record(f, "List pending orders", "GET", "/orders?status=pending&limit=2", 200)
    items = [{"product": "Wool coat", "quantity": 1, "price": "9000.00"}]
    record(f, "Update items while pending", "PATCH", order, 200, {"items": items})
    record(f, "Mark as paid", "PATCH", order, 200, {"status": "paid"})
    record(f, "Cancel order", "POST", f"{order}/cancel", 200)

    f = "2. Idempotency"
    record(f, "First request creates", "POST", "/orders", 201, ORDER, idempotent=True, new_key=True)
    name = "Same key returns the same order"
    record(f, name, "POST", "/orders", 201, ORDER, idempotent=True, replayed=True)
    different = {**ORDER, "items": items}
    record(f, "Same key, different body", "POST", "/orders", 422, different, idempotent=True)

    f = "3. Errors"
    bad = {
        "customer": {"name": "Asha", "email": "not-an-email"},
        "items": [{"product": "Silk scarf", "quantity": 0, "price": "-5"}],
    }
    missing = "/orders/00000000-0000-0000-0000-000000000000"
    record(f, "No API key", "POST", "/orders", 401, ORDER, auth=False)
    record(f, "Invalid fields", "POST", "/orders", 422, bad)
    record(f, "Unknown order", "GET", missing, 404, auth=False)
    record(f, "Ship before paid", "PATCH", order, 409, {"status": "shipped"})
    record(f, "Mark as paid", "PATCH", order, 200, {"status": "paid"})
    record(f, "Edit items after paid", "PATCH", order, 409, {"items": items})
    record(f, "Mark as shipped", "PATCH", order, 200, {"status": "shipped"})
    record(f, "Cancel after shipped", "POST", f"{order}/cancel", 409)

    collection = {
        "info": {
            "name": "Order Management API",
            "description": (
                f"Every saved example is a real response from {BASE_URL}.\n\n"
                "Set the `api_key` collection variable, then run the folders from top to bottom."
            ),
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "variable": [
            {"key": "base_url", "value": BASE_URL},
            {"key": "api_key", "value": ""},
            {"key": "order_id", "value": ""},
            {"key": "idempotency_key", "value": ""},
        ],
        "item": [{"name": name, "item": requests} for name, requests in folders.items()],
    }
    text = json.dumps(collection, indent=2) + "\n"
    assert API_KEY not in text
    OUTPUT.write_text(text)
    print(f"Saved {OUTPUT}")


if __name__ == "__main__":
    main()
