"""Database connection, schema upgrades and the link to the storage directory."""

from uuid import UUID, uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

from terrascope.domain.errors import StorageError, UnusableValueError
from terrascope.storage.files import FileStore
from terrascope.storage.schema import installation, stored_file

DatabaseUnavailableError = sa.exc.OperationalError
"""Raised when the server cannot be reached. Lets other layers avoid SQLAlchemy."""


def create_engine(url: str) -> sa.Engine:
    """Create an engine. Connections are tested before use, so a restart is survived."""
    engine = sa.create_engine(url, pool_pre_ping=True)
    sa.event.listen(engine, "handle_error", _explain_data_error)
    return engine


def _explain_data_error(context: sa.engine.ExceptionContext) -> None:
    """Replace errors about a value, whose message would contain the whole statement."""
    if isinstance(context.sqlalchemy_exception, sa.exc.DataError):
        raise UnusableValueError("a value cannot be stored")


def driver_url(engine: sa.Engine) -> str:
    """Return the address in the form that psycopg itself understands. It has the password."""
    return engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def upgrade(engine: sa.Engine) -> None:
    """Apply every migration that has not been applied yet, each in its own transaction."""
    config = _config()
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "heads")


def is_current(engine: sa.Engine) -> bool:
    """Whether every migration has been applied."""
    script = ScriptDirectory.from_config(_config())
    with engine.connect() as connection:
        latest = MigrationContext.configure(connection).get_current_heads()
    # The database names only its latest migrations. This adds all that they depend on.
    applied = {revision.revision for revision in script.get_all_current(latest)}
    return applied.issuperset(script.get_heads())


def bind_storage(engine: sa.Engine, files: FileStore) -> None:
    """Check that the database and the storage directory belong together.

    With the wrong pair, every version would look lost and every file orphaned. Clean-up would
    then delete good files after a week.

    Raises:
        StorageError: If they do not belong together.
    """
    with engine.begin() as connection:
        connection.execute(sa.text("LOCK TABLE installation IN EXCLUSIVE MODE"))
        expected: UUID | None = connection.execute(
            sa.select(installation.c.storage_id)
        ).scalar_one_or_none()
        found = files.read_id()
        if expected is None:
            recorded = connection.execute(sa.select(stored_file.c.path)).scalars().all()
            if found is not None or (
                recorded and not any((files.root / path).exists() for path in recorded)
            ):
                raise StorageError(
                    f"{files.root} belongs to a different database. Use an empty directory"
                )
            expected = uuid4()
            connection.execute(sa.insert(installation).values(storage_id=expected))
            files.write_id(expected)
        elif found != expected:
            raise StorageError(
                f"{files.root} is not the storage directory of this database."
                " Check TERRASCOPE_STORAGE_DIR and TERRASCOPE_DATABASE_URL"
            )


def _config() -> Config:
    config = Config()
    config.set_main_option("script_location", "terrascope.storage:migrations")
    config.set_main_option("path_separator", "newline")
    config.set_main_option(
        "version_locations",
        "terrascope.storage:migrations/versions\nprocrastinate.contrib.alembic:versions",
    )
    return config
