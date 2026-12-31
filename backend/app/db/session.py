from functools import lru_cache
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.timing import time_queries


@lru_cache
def get_engine():
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        # Searches read group memberships, so an unreachable database must fail quickly.
        connect_args={"connect_timeout": 5},
    )
    time_queries(engine)
    return engine


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db_session() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
