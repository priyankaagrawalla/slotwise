from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings

# pool_pre_ping: hosted Postgres (Neon, Render...) drops idle connections;
# this checks a pooled connection is alive before handing it out instead
# of failing the first request after an idle period.
engine = create_engine(settings.database_url, pool_pre_ping=True)

# Each request gets its own session from this factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    """FastAPI dependency: opens a DB session, gives it to the endpoint,
    and always closes it afterwards (even if the endpoint raises).

    Closing a session with an uncommitted transaction rolls it back, so a
    request that fails half-way never leaves partial writes behind."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
