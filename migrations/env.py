"""Alembic environment. Migrations run as the schema owner (CT_MIGRATION_DATABASE_URL)."""

import os

from alembic import context
from sqlalchemy import create_engine, text

from app.config import get_settings
from app.models import Base

target_metadata = Base.metadata


def _url() -> str:
    return os.environ.get("CT_MIGRATION_DATABASE_URL") or get_settings().migration_database_url


def include_name(name, type_, parent_names):
    if type_ == "schema":
        return name == "ct"
    return True


def run_migrations_online() -> None:
    engine = create_engine(_url())
    with engine.connect() as connection:
        connection.execute(text("CREATE SCHEMA IF NOT EXISTS ct"))
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_schemas=True,
            include_name=include_name,
            version_table_schema="ct",
        )
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
