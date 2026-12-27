"""Settings read from ``TERRASCOPE_*`` environment variables or a local ``.env`` file."""

from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_KEY_LENGTH = 24


class Settings(BaseSettings):
    """Configuration of one installation. The database URL is secret and never printed."""

    model_config = SettingsConfigDict(
        env_prefix="TERRASCOPE_",
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,  # an error message must not repeat a secret
    )

    database_url: SecretStr
    storage_dir: Path = Path("storage")
    api_key: SecretStr | None = None
    """Needed for every request that changes something. Without it, the API is read-only."""

    @field_validator("api_key")
    @classmethod
    def _long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value():
            return None
        if len(value.get_secret_value()) < MIN_KEY_LENGTH:
            raise ValueError(f"must have at least {MIN_KEY_LENGTH} characters")
        return value
