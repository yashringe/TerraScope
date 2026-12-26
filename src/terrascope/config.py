"""Settings read from ``TERRASCOPE_*`` environment variables or a local ``.env`` file."""

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration of one installation. The database URL is secret and never printed."""

    model_config = SettingsConfigDict(env_prefix="TERRASCOPE_", env_file=".env", extra="ignore")

    database_url: SecretStr
    storage_dir: Path = Path("storage")
