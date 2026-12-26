"""Smoke tests for :mod:`app.core.config`."""

from collections.abc import Iterator

import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.db.engine import create_engine

POSTGRES_ENV = {
    "POSTGRES_USER": "finhealth",
    "POSTGRES_PASSWORD": "secret",
    "POSTGRES_DB": "finhealth",
}


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    """Ensure each test sees a fresh ``get_settings()`` instance."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defaults match the documented values when no env is set."""
    for name, value in POSTGRES_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    # _env_file=None forces Settings to read only from the process env,
    # not from a local .env file (which may override defaults in dev).
    settings = Settings(_env_file=None)

    assert settings.APP_NAME == "finhealth"
    assert settings.DEBUG is False
    assert settings.SECRET_KEY == "change-me-in-production"
    assert settings.POSTGRES_HOST == "postgres"
    assert settings.POSTGRES_PORT == 5432
    assert settings.CORS_ORIGINS == ["http://localhost:8000"]


def test_removed_model_and_pdf_settings_are_not_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Model credentials and PDF upload settings are gone from the config surface."""
    for name, value in POSTGRES_ENV.items():
        monkeypatch.setenv(name, value)
    removed_fields = {
        "LLM_PROVIDER",
        "LLM_API_ENDPOINT",
        "LLM_API_KEY",
        "LLM_MODEL",
        "LLM_TIMEOUT",
        "LLM_MAX_RETRIES",
        "LLM_MAX_INPUT_CHARS",
        "LLM_CHUNK_OVERLAP_CHARS",
        "LLM_MERCHANT_NORMALIZATION_ENABLED",
        "PDF_UPLOAD_DIR",
        "MAX_FILE_SIZE_MB",
    }
    assert removed_fields.isdisjoint(Settings.model_fields)

    for name in removed_fields:
        monkeypatch.setenv(name, "legacy-value")
    settings = Settings(_env_file=None)

    for name in removed_fields:
        assert not hasattr(settings, name)


def test_default_postgres_topology(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset host and port use the documented PostgreSQL defaults."""
    for name, value in POSTGRES_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)

    settings = Settings(_env_file=None)
    assert settings.POSTGRES_HOST == "postgres"
    assert settings.POSTGRES_PORT == 5432


def test_settings_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Environment variables override defaults."""
    monkeypatch.setenv("APP_NAME", "finhealth-test")
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("SECRET_KEY", "super-secret")
    monkeypatch.setenv("POSTGRES_USER", "custom-user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "custom-password")
    monkeypatch.setenv("POSTGRES_HOST", "custom-postgres")
    monkeypatch.setenv("POSTGRES_PORT", "55432")
    monkeypatch.setenv("POSTGRES_DB", "custom-db")
    monkeypatch.setenv("CORS_ORIGINS", '["https://example.com","https://api.example.com"]')

    settings = Settings(_env_file=None)

    assert settings.APP_NAME == "finhealth-test"
    assert settings.DEBUG is True
    assert settings.SECRET_KEY == "super-secret"
    assert settings.POSTGRES_USER == "custom-user"
    assert settings.POSTGRES_PASSWORD == "custom-password"
    assert settings.POSTGRES_HOST == "custom-postgres"
    assert settings.POSTGRES_PORT == 55432
    assert settings.POSTGRES_DB == "custom-db"
    assert settings.CORS_ORIGINS == [
        "https://example.com",
        "https://api.example.com",
    ]


def test_get_settings_is_cached() -> None:
    """``get_settings`` returns the same object across calls (lru_cache)."""
    first = get_settings()
    second = get_settings()

    assert first is second


def test_get_settings_cache_clear_returns_fresh_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clearing the cache picks up new environment values."""
    first = get_settings()
    assert first.APP_NAME == "finhealth"

    monkeypatch.setenv("APP_NAME", "after-clear")
    get_settings.cache_clear()

    second = get_settings()
    assert second.APP_NAME == "after-clear"
    assert second is not first


def test_settings_extra_fields_are_ignored() -> None:
    """Unknown env vars do not raise (extra='ignore')."""
    import os

    os.environ["FINHEALTH_UNKNOWN_FIELD"] = "irrelevant"
    try:
        settings = Settings()  # must not raise
        assert settings.APP_NAME == "finhealth"
    finally:
        del os.environ["FINHEALTH_UNKNOWN_FIELD"]


def test_settings_rejects_invalid_debug_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-boolean ``DEBUG`` values fail validation with a clear error."""
    monkeypatch.setenv("DEBUG", "not-a-bool")

    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("field", ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"])
@pytest.mark.parametrize("value", [None, ""])
def test_postgres_only_required_fields_fail_fast(
    monkeypatch: pytest.MonkeyPatch, field: str, value: str | None
) -> None:
    for name, setting in POSTGRES_ENV.items():
        monkeypatch.setenv(name, setting)
    if value is None:
        monkeypatch.delenv(field, raising=False)
    else:
        monkeypatch.setenv(field, value)
    with pytest.raises(ValidationError, match=field):
        Settings(_env_file=None)


def test_postgres_only_host_and_port_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in POSTGRES_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)

    settings = Settings(_env_file=None)
    assert settings.POSTGRES_HOST == "postgres"
    assert settings.POSTGRES_PORT == 5432

    monkeypatch.setenv("POSTGRES_HOST", "")
    with pytest.raises(ValidationError, match="POSTGRES_HOST"):
        Settings(_env_file=None)

    monkeypatch.setenv("POSTGRES_HOST", "db")
    for invalid_port in ("", "not-a-number", "0", "65536"):
        monkeypatch.setenv("POSTGRES_PORT", invalid_port)
        with pytest.raises(ValidationError, match="POSTGRES_PORT"):
            Settings(_env_file=None)


def test_postgres_only_url_uses_raw_values_and_masks_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    password = "p@ss:w0rd/foo#bar"
    values = POSTGRES_ENV | {
        "POSTGRES_PASSWORD": password,
        "POSTGRES_HOST": "db",
        "POSTGRES_PORT": "5433",
        "POSTGRES_DB": "ledger",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    database_url = Settings(_env_file=None).database_url
    assert database_url.drivername == "postgresql+asyncpg"
    assert database_url.password == password
    assert password not in database_url.render_as_string(hide_password=True)
    assert "DATABASE_URL" not in Settings.model_fields
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        "app.db.engine.create_async_engine",
        lambda url, **kwargs: captured.update(url=url, kwargs=kwargs),
    )
    create_engine(database_url, debug=True)
    assert captured == {"url": database_url, "kwargs": {"echo": True}}
