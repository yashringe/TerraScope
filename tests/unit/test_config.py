import pytest
from pydantic import ValidationError

from terrascope.config import Settings


def test_the_database_password_is_never_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", "postgresql+psycopg://user:hunter2@host/db")
    settings = Settings(_env_file=None)
    assert "hunter2" not in f"{settings!r} {settings}"
    assert "hunter2" in settings.database_url.get_secret_value()


def test_a_short_api_key_is_refused_and_an_empty_one_means_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", "postgresql+psycopg://user:x@host/db")
    monkeypatch.setenv("TERRASCOPE_API_KEY", "")
    assert Settings(_env_file=None).api_key is None
    monkeypatch.setenv("TERRASCOPE_API_KEY", "guessme")
    with pytest.raises(ValidationError, match="at least 24") as caught:
        Settings(_env_file=None)
    assert "guessme" not in str(caught.value)
