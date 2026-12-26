"""Database connection and schema upgrades."""

import sqlalchemy as sa
from alembic import command
from alembic.config import Config


def create_engine(url: str) -> sa.Engine:
    """Create an engine. Connections are tested before use, so a restart is survived."""
    return sa.create_engine(url, pool_pre_ping=True)


def driver_url(engine: sa.Engine) -> str:
    """Return the address in the form that psycopg itself understands. It has the password."""
    return engine.url.set(drivername="postgresql").render_as_string(hide_password=False)


def upgrade(engine: sa.Engine) -> None:
    """Apply every migration that has not been applied yet, each in its own transaction."""
    config = Config()
    config.set_main_option("script_location", "terrascope.storage:migrations")
    config.set_main_option("path_separator", "newline")
    config.set_main_option(
        "version_locations",
        "terrascope.storage:migrations/versions\nprocrastinate.contrib.alembic:versions",
    )
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "heads")
