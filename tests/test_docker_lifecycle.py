"""Compose topology contracts for PostgreSQL deployment."""

from __future__ import annotations

import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BASE_COMPOSE = ROOT / "docker-compose.yml"
SELF_HOSTED_COMPOSE = ROOT / "docker-compose.self-hosted.yml"
POSTGRES_FIELDS = {
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
}


def _compose(path: Path) -> dict[str, object]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _environment(service: dict[str, object]) -> dict[str, str]:
    environment = service["environment"]
    assert isinstance(environment, dict)
    return environment


def test_base_compose_has_the_single_ordered_migration_owner() -> None:
    compose = _compose(BASE_COMPOSE)
    services = compose["services"]
    assert isinstance(services, dict)

    postgres = services["postgres"]
    migrate = services["migrate"]
    finhealth = services["finhealth"]
    assert isinstance(postgres, dict)
    assert isinstance(migrate, dict)
    assert isinstance(finhealth, dict)

    assert str(postgres["image"]).startswith("postgres:16")
    assert postgres["healthcheck"]
    assert migrate["command"] == ["alembic", "upgrade", "head"]
    assert migrate["restart"] == "no"

    migrate_dependencies = migrate["depends_on"]
    finhealth_dependencies = finhealth["depends_on"]
    assert isinstance(migrate_dependencies, dict)
    assert isinstance(finhealth_dependencies, dict)
    assert migrate_dependencies["postgres"]["condition"] == "service_healthy"
    assert finhealth_dependencies["postgres"]["condition"] == "service_healthy"
    assert finhealth_dependencies["migrate"]["condition"] == "service_completed_successfully"


def test_compose_passes_structured_postgres_settings_without_database_url() -> None:
    compose = _compose(BASE_COMPOSE)
    services = compose["services"]
    assert isinstance(services, dict)

    for service_name in ("postgres", "migrate", "finhealth"):
        service = services[service_name]
        assert isinstance(service, dict)
        environment = _environment(service)
        assert environment.keys() >= POSTGRES_FIELDS
        assert "DATABASE_URL" not in environment

    finhealth_volumes = services["finhealth"]["volumes"]
    assert isinstance(finhealth_volumes, list)
    assert "./shared:/app/shared" in finhealth_volumes
    assert all("/app/data" not in volume for volume in finhealth_volumes)


def test_base_compose_parameterizes_only_the_published_app_port() -> None:
    compose = _compose(BASE_COMPOSE)
    services = compose["services"]
    assert isinstance(services, dict)
    finhealth = services["finhealth"]
    assert isinstance(finhealth, dict)

    assert finhealth["ports"] == ["${APP_PORT:-8000}:8000"]
    assert "APP_PORT" not in _environment(finhealth)

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert '"--port", "8000"' in dockerfile
    assert "http://127.0.0.1:8000/api/v1/health" in dockerfile


def test_base_compose_omits_removed_llm_and_pdf_settings() -> None:
    compose = _compose(BASE_COMPOSE)
    services = compose["services"]
    assert isinstance(services, dict)
    finhealth = services["finhealth"]
    assert isinstance(finhealth, dict)
    environment = _environment(finhealth)

    removed_settings = {
        "LLM_PROVIDER",
        "LLM_API_ENDPOINT",
        "LLM_API_KEY",
        "LLM_MODEL",
        "LLM_TIMEOUT",
        "LLM_MAX_RETRIES",
        "LLM_MAX_INPUT_CHARS",
        "LLM_CHUNK_OVERLAP_CHARS",
        "PDF_UPLOAD_DIR",
        "MAX_FILE_SIZE_MB",
    }
    assert removed_settings.isdisjoint(environment)
    assert "ollama" not in services


def test_self_hosted_overlay_is_removed() -> None:
    base = BASE_COMPOSE.read_text(encoding="utf-8")
    assert "migrate:" in base
    assert not SELF_HOSTED_COMPOSE.exists()


def test_dockerfile_runtime_starts_uvicorn_without_running_alembic() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    command = dockerfile.rsplit("CMD ", maxsplit=1)[1]

    assert '"uvicorn", "app.main:app"' in command
    assert "alembic upgrade" not in command


def test_dockerfile_drops_pdf_runtime_libraries_and_keeps_shared_history_mount() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    for removed in ("libgl1", "libglib2.0-0", "pikepdf", "pdfplumber"):
        assert removed not in dockerfile
    assert "mkdir -p /app/shared" in dockerfile


def test_pyproject_drops_pdf_and_llm_runtime_dependencies() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime = project["project"]["dependencies"]
    dev = project["project"]["optional-dependencies"]["dev"]

    for package in ("pikepdf", "markitdown", "pdfplumber", "httpx"):
        assert not any(dep.startswith(package) for dep in runtime)
    assert not any(dep.startswith("reportlab") for dep in dev)
    assert any(dep.startswith("httpx") for dep in dev)
