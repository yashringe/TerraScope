import pytest

from terrascope.config import Settings


def test_the_database_password_is_never_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERRASCOPE_DATABASE_URL", "postgresql+psycopg://user:hunter2@host/db")
    settings = Settings(_env_file=None)
    assert "hunter2" not in f"{settings!r} {settings}"
    assert "hunter2" in settings.database_url.get_secret_value()
