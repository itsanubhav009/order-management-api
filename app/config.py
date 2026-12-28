from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration from environment variables, or a local .env file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    api_key: str = Field(min_length=16)
    rate_limit_writes: int = Field(default=30, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    trust_proxy_headers: bool = False

    @property
    def sqlalchemy_url(self) -> str:
        # Hosts hand out postgres:// or postgresql:// URLs. SQLAlchemy needs the driver named.
        _, _, rest = self.database_url.partition("://")
        return f"postgresql+psycopg://{rest}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
