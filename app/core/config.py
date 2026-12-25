"""Application configuration loaded from environment variables and `.env`."""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    """Strongly-typed application settings.

    Values are read first from environment variables, then from a local
    ``.env`` file if present. All fields are fully type-annotated so the
    configuration surface is introspectable and ``mypy --strict`` clean.

    Ingestion is JSON-only: there are no model credentials or PDF upload
    settings to configure.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application ----------------------------------------------------------------
    APP_NAME: str = Field(
        default="finhealth",
        description="Human-readable name of the application.",
    )
    DEBUG: bool = Field(
        default=False,
        description="Enable debug mode (verbose logs, autoreload, etc.).",
    )

    # Security -------------------------------------------------------------------
    SECRET_KEY: str = Field(
        default="change-me-in-production",
        description="Secret used for signing sessions, tokens, etc.",
    )

    # Database -------------------------------------------------------------------
    POSTGRES_USER: str = Field(min_length=1, description="PostgreSQL login role.")
    POSTGRES_PASSWORD: str = Field(min_length=1, description="PostgreSQL login password.")
    POSTGRES_HOST: str = Field(default="postgres", description="PostgreSQL host name.")
    POSTGRES_PORT: int = Field(default=5432, ge=1, le=65535, description="PostgreSQL port.")
    POSTGRES_DB: str = Field(min_length=1, description="PostgreSQL database name.")

    # CORS -----------------------------------------------------------------------
    CORS_ORIGINS: list[str] = Field(
        default_factory=lambda: ["http://localhost:8000"],
        description="Allowed origins for CORS requests (JSON list in env).",
    )

    @field_validator("POSTGRES_HOST", mode="before")
    @classmethod
    def _reject_empty_postgres_host(cls, value: object) -> object:
        if value == "":
            raise ValueError("POSTGRES_HOST must not be empty")
        return value

    @property
    def database_url(self) -> URL:
        """Build the async PostgreSQL URL from validated raw environment values."""
        return URL.create(
            "postgresql+asyncpg",
            username=self.POSTGRES_USER,
            password=self.POSTGRES_PASSWORD,
            host=self.POSTGRES_HOST,
            port=self.POSTGRES_PORT,
            database=self.POSTGRES_DB,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached :class:`Settings` instance.

    The cache keeps a single parsed settings object per process so we don't
    re-read ``.env`` on every request. Tests can clear the cache via
    ``get_settings.cache_clear()`` to pick up new environment values.
    """
    return Settings()
