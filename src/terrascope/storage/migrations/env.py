"""Alembic environment. The caller supplies the connection, so no URL is stored in a file."""

from alembic import context

from terrascope.storage.schema import metadata


def _is_ours(name: str | None, kind: str, _parents: object) -> bool:
    """Ignore the tables that PostGIS creates, so a generated migration never drops them."""
    return kind != "table" or name in metadata.tables


context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=metadata,
    include_name=_is_ours,
    transaction_per_migration=True,
)
with context.begin_transaction():
    context.run_migrations()
