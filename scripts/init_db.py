"""Create any missing tables. Safe to run again: python -m scripts.init_db"""

from app.db import engine
from app.models import Base

if __name__ == "__main__":
    Base.metadata.create_all(engine)
    print("Tables ready:", ", ".join(sorted(Base.metadata.tables)))
