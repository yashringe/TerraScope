"""Settings read from ``TERRASCOPE_*`` environment variables or a local ``.env`` file."""

from pathlib import Path
from typing import Self

from pydantic import Field, SecretStr, field_validator, model_validator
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

    assistant_url: str | None = None
    """Address of an OpenAI-compatible language model. Without it, fixed rules read questions."""

    assistant_model: str | None = None
    assistant_key: SecretStr | None = None
    assistant_temperature: float | None = 0.0
    assistant_daily_tokens: int = Field(default=300_000, ge=0)

    @field_validator(
        "assistant_url", "assistant_model", "assistant_key", "assistant_temperature", mode="before"
    )
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def _names_a_model(self) -> Self:
        if self.assistant_url and not self.assistant_model:
            raise ValueError("TERRASCOPE_ASSISTANT_URL needs TERRASCOPE_ASSISTANT_MODEL as well")
        return self

    @field_validator("api_key")
    @classmethod
    def _long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value():
            return None
        if len(value.get_secret_value()) < MIN_KEY_LENGTH:
            raise ValueError(f"must have at least {MIN_KEY_LENGTH} characters")
        return value
