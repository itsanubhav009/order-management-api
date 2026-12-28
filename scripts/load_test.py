"""Send a burst of writes to a running API and show the rate limiter at work.

    BASE_URL=https://... API_KEY=... python -m scripts.load_test

Every request uses the same Idempotency-Key, so the burst creates one order, not dozens.
"""

import os
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx

BASE_URL = os.environ["BASE_URL"].rstrip("/")
REQUESTS, WORKERS, WINDOW = 60, 10, 60

ORDER = {
    "customer": {"name": "Load Test", "email": "load@example.com"},
    "items": [{"product": "Silk scarf", "quantity": 1, "price": "1499.00"}],
}
HEADERS = {"X-API-Key": os.environ["API_KEY"], "Idempotency-Key": f"load-{uuid.uuid4()}"}


def main() -> None:
    # Do not start near the end of a window: the burst would be split across two.
    left = WINDOW - time.time() % WINDOW
    if left < 20:
        time.sleep(left + 1)

    with httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=30) as client:

        def send(_: int) -> tuple[httpx.Response, float]:
            started = time.perf_counter()
            response = client.post("/orders", json=ORDER)
            return response, time.perf_counter() - started

        print(f"POST {BASE_URL}/orders  {REQUESTS} requests, {WORKERS} at a time")
        started = time.perf_counter()
        with ThreadPoolExecutor(WORKERS) as pool:
            results = list(pool.map(send, range(REQUESTS)))
        elapsed = time.perf_counter() - started

        responses = [response for response, _ in results]
        times = sorted(seconds for _, seconds in results)
        created = [r for r in responses if r.status_code == 201]
        blocked = [r for r in responses if r.status_code == 429]

        print(f"Finished in {elapsed:.1f}s\n")
        for status, count in sorted(Counter(r.status_code for r in responses).items()):
            print(f"  HTTP {status}: {count}")
        print(f"  Different orders created: {len({r.json()['id'] for r in created})}")
        print(f"  Response time: median {times[len(times) // 2] * 1000:.0f} ms, ", end="")
        print(f"slowest {times[-1] * 1000:.0f} ms")

        if blocked:
            wait = int(blocked[-1].headers["Retry-After"])
            print(f"\nA blocked response:\n  HTTP 429, Retry-After: {wait}\n  {blocked[-1].text}")
            print(f"\nWaiting {wait}s as told, then sending one more...")
            time.sleep(wait + 1)
            print(f"  HTTP {send(0)[0].status_code}")


if __name__ == "__main__":
    main()
