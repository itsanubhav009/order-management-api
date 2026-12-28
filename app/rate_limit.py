"""Fixed-window rate limiting, counted in Postgres.

The API can run as several instances at once, so an in-memory counter would let each
instance allow the full limit. A shared row in the database gives one true count.
"""

import time
from typing import Annotated

from fastapi import Depends, Request, Response
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.models import RateLimitCounter
from app.security import require_api_key


def client_address(request: Request) -> str:
    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded[:100]
    return request.client.host if request.client else "unknown"


def count_request(client: str, window_start: int) -> int:
    """Add one to the client's counter for this window and return the new value."""
    # Its own short transaction: the request must stay counted even if the write that
    # follows fails, and the row lock must not be held while an order is saved.
    with SessionLocal.begin() as session:
        count = session.scalar(
            insert(RateLimitCounter)
            .values(client=client, window_start=window_start, count=1)
            .on_conflict_do_update(
                index_elements=["client", "window_start"],
                set_={"count": RateLimitCounter.count + 1},
            )
            .returning(RateLimitCounter.count)
        )
        if count == 1:  # First request of a new window: drop this client's old rows.
            session.execute(
                delete(RateLimitCounter).where(
                    RateLimitCounter.client == client,
                    RateLimitCounter.window_start < window_start,
                )
            )
    return count


def limit_writes(
    request: Request,
    response: Response,
    _: Annotated[None, Depends(require_api_key)],  # Reject a bad key before counting.
) -> None:
    settings = get_settings()
    limit, window = settings.rate_limit_writes, settings.rate_limit_window_seconds
    now = int(time.time())
    window_start = now - now % window

    count = count_request(client_address(request), window_start)
    headers = {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(max(limit - count, 0)),
    }
    if count > limit:
        retry_after = window_start + window - now
        raise ApiError(
            429,
            "rate_limited",
            f"Too many write requests. Try again in {retry_after} seconds.",
            headers={**headers, "Retry-After": str(retry_after)},
        )
    response.headers.update(headers)
