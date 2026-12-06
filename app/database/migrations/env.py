"""Alembic entry point for the application-supplied connection."""

from typing import cast

from alembic import context
from sqlalchemy.engine import Connection

from app.database.schema import metadata

connection = cast(Connection, context.config.attributes["connection"])
context.configure(connection=connection, target_metadata=metadata, render_as_batch=True)

with context.begin_transaction():
    context.run_migrations()
