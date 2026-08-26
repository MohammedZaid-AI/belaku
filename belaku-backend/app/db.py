import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

load_dotenv()

DATABASE_URL = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)

# ponytail: sync engine + pool_pre_ping is enough for MVP traffic;
# move to create_async_engine if FastAPI handlers start blocking.
engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_session():
    """FastAPI dependency."""
    with SessionLocal() as session:
        yield session
