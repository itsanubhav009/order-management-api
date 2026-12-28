import secrets
from typing import Annotated

from fastapi import Security
from fastapi.security import APIKeyHeader

from app.config import get_settings
from app.errors import ApiError

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(api_key: Annotated[str | None, Security(api_key_header)]) -> None:
    # compare_digest takes the same time wherever the strings differ, so response time
    # does not reveal how much of a guessed key was right.
    expected = get_settings().api_key.encode()
    if api_key is None or not secrets.compare_digest(api_key.encode(), expected):
        raise ApiError(401, "unauthorized", "Send a valid API key in the X-API-Key header.")
