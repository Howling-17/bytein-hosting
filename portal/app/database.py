import os

from sqlalchemy import URL, create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    pass


DATABASE_URL = os.getenv("PORTAL_DATABASE_URL")
if DATABASE_URL is None and os.getenv("PORTAL_DB_HOST"):
    DATABASE_URL = URL.create(
        "postgresql+psycopg",
        username=os.getenv("PORTAL_DB_USER", "bytein_hosting"),
        password=os.getenv("PORTAL_DB_PASSWORD", ""),
        host=os.getenv("PORTAL_DB_HOST"),
        port=int(os.getenv("PORTAL_DB_PORT", "5432")),
        database=os.getenv("PORTAL_DB_NAME", "bytein_hosting"),
    )
DATABASE_URL = DATABASE_URL or "sqlite:///./bytein-hosting-portal.db"
is_sqlite = getattr(DATABASE_URL, "drivername", DATABASE_URL).startswith("sqlite")
engine_options = {
    "connect_args": {"check_same_thread": False} if is_sqlite else {},
    "pool_pre_ping": True,
}
if is_sqlite and str(DATABASE_URL) in {"sqlite://", "sqlite:///:memory:"}:
    engine_options["poolclass"] = StaticPool
engine = create_engine(DATABASE_URL, **engine_options)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
