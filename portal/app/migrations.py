from collections.abc import Callable

from sqlalchemy import Connection, inspect, select, text

from app.database import Base, engine
from app.models import SchemaVersion, SupportMessage, SupportTicket


def upgrade_schema() -> None:
    """Create the initial schema once, then apply explicit forward migrations."""
    with engine.begin() as connection:
        SchemaVersion.__table__.create(bind=connection, checkfirst=True)
        current = connection.execute(
            select(SchemaVersion.version).order_by(SchemaVersion.version.desc()).limit(1)
        ).scalar_one_or_none()

        if current is None:
            # Baseline existing development databases without deleting their data.
            Base.metadata.create_all(bind=connection)
            connection.execute(SchemaVersion.__table__.insert().values(version=1))
            current = 1

        for version, migration in MIGRATIONS:
            if version > current:
                migration(connection)
                connection.execute(SchemaVersion.__table__.insert().values(version=version))


# Add immutable, forward-only functions here as (version, migration) entries.
def add_support_tables(connection: Connection) -> None:
    SupportTicket.__table__.create(bind=connection, checkfirst=True)
    SupportMessage.__table__.create(bind=connection, checkfirst=True)


def add_extra_contract_capacity(connection: Connection) -> None:
    columns = {column["name"] for column in inspect(connection).get_columns("portal_contracts")}
    if "extra_service_slots" not in columns:
        connection.execute(text(
            "ALTER TABLE portal_contracts ADD COLUMN extra_service_slots INTEGER NOT NULL DEFAULT 0"
        ))


def add_cpu_limits(connection: Connection) -> None:
    for table in ("portal_plans", "portal_contracts", "portal_services"):
        columns = {column["name"] for column in inspect(connection).get_columns(table)}
        if "cpu_limit_percent" not in columns:
            connection.execute(text(
                f"ALTER TABLE {table} ADD COLUMN cpu_limit_percent INTEGER NOT NULL DEFAULT 100"
            ))


MIGRATIONS: tuple[tuple[int, Callable[[Connection], None]], ...] = (
    (2, add_support_tables),
    (3, add_extra_contract_capacity),
    (4, add_cpu_limits),
)
