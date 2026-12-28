from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings

engine = create_engine(
    get_settings().sqlalchemy_url,
    pool_size=5,
    max_overflow=5,
    # Test a pooled connection before using it: serverless databases drop idle ones.
    pool_pre_ping=True,
    # prepare_threshold=None turns off prepared statements, which do not work reliably
    # through a transaction-mode pooler such as the one in front of Neon.
    connect_args={"prepare_threshold": None, "connect_timeout": 10},
)

SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
