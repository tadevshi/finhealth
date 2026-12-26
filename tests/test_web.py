"""Integration tests for the web (HTML) routes.

These tests verify the Phase 0 frontend shell wired in Work Unit 5:

* ``GET /`` redirects to ``/dashboard``, which returns a server-rendered HTML document.
* The base template loads Tailwind (Play CDN), HTMX, and Alpine.js
  from the configured CDNs.
* Tailwind utility classes are present (proves the script tag is
  rendered and the template is valid).
* The dark-mode mechanism is in place: a pre-paint script that reads
  ``prefers-color-scheme`` and an Alpine component for the toggle.
* The app name from ``Settings.APP_NAME`` is rendered.
* The retired ``/upload`` page and its navigation links are gone.

The tests do *not* execute JavaScript — they assert the rendered
markup. Behavioural dark-mode coverage (e.g. clicking the toggle
flips a class) is the job of an end-to-end browser test and is out
of scope for Phase 0.
"""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app import __version__
from app.core.config import Settings

# ---------------------------------------------------------------------------
# Constants — the substrings asserted below mirror the CDN URLs, Alpine
# component names, and Tailwind class names baked into base.html. Centralising
# them here makes it obvious if the template drifts from the test contract.
# ---------------------------------------------------------------------------

INDEX_PATH = "/"

# CDN URLs (also used in base.html — keep the test and template in sync).
HTMX_CDN = "https://unpkg.com/htmx.org@1.9.12"
ALPINE_CDN = "https://unpkg.com/alpinejs@3.14.1/dist/cdn.min.js"
TAILWIND_CDN = "https://cdn.tailwindcss.com"

# Markup markers
ALPINE_COMPONENT = "darkMode"
PREFERS_DARK_QUERY = "prefers-color-scheme: dark"
LOCALSTORAGE_KEY = "localStorage"
DARK_TOGGLE_TESTID = 'data-testid="dark-mode-toggle"'
TAILWIND_CONFIG_MARKER = "tailwind.config"
TAILWIND_DARKMODE_CLASS = "darkMode: 'class'"

# Tailwind utility classes that must appear in the rendered body.
# Picked from base.html and index.html so a typo in either file fails
# the test. The v5 redesign swaps ``bg-white dark:bg-gray-900`` for
# the deep slate ``bg-canvas`` token (see the Tailwind config in
# base.html).
EXPECTED_TAILWIND_CLASSES = (
    "min-h-screen",  # base.html body
    "bg-canvas",  # base.html body
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def app_under_test(test_settings: Settings) -> AsyncIterator[FastAPI]:
    """Yield the FastAPI app instance the ``client`` fixture is bound to.

    Useful for tests that need to inspect ``app.state`` directly
    (e.g. to confirm ``settings`` is wired). The ``client`` fixture in
    :mod:`tests.conftest` is the source of truth for the HTTP layer;
    this fixture is a convenience for app-level assertions.
    """
    from app.main import create_app

    yield create_app(test_settings)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_index_returns_200_html(client: AsyncClient) -> None:
    """``GET /`` responds 200 with ``text/html`` content type.

    The root handler redirects to ``/dashboard``;
    ``follow_redirects=True`` follows the 307 to the dashboard page
    and asserts the destination returns 200 + ``text/html``.
    """
    response = await client.get(INDEX_PATH, follow_redirects=True)

    assert response.status_code == 200
    content_type = response.headers["content-type"]
    assert content_type.startswith("text/html"), (
        f"Expected text/html response, got {content_type!r}"
    )


@pytest.mark.asyncio
async def test_index_contains_html5_doctype_and_viewport(client: AsyncClient) -> None:
    """The rendered document declares HTML5 and sets a mobile viewport."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert "<!DOCTYPE html>" in body
    assert 'charset="UTF-8"' in body
    assert 'name="viewport"' in body
    assert "width=device-width" in body


@pytest.mark.asyncio
async def test_index_title_uses_app_name_from_settings(
    client: AsyncClient, test_settings: Settings
) -> None:
    """The ``<title>`` reflects ``Settings.APP_NAME`` (defaults to "finhealth")."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    # The dashboard title extends the app name with the page label.
    assert test_settings.APP_NAME in body
    assert "<title>" in body
    assert "</title>" in body


# ---------------------------------------------------------------------------
# Frontend stack: HTMX, Alpine.js, Tailwind CSS
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_index_loads_htmx_via_cdn(client: AsyncClient) -> None:
    """A ``<script>`` tag references the HTMX CDN URL."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert HTMX_CDN in body, (
        f"HTMX CDN URL {HTMX_CDN!r} not found in rendered body. Check app/web/templates/base.html."
    )
    # Make sure the script tag is opened, not just the URL as text.
    assert f'src="{HTMX_CDN}"' in body


@pytest.mark.asyncio
async def test_index_loads_alpine_via_cdn(client: AsyncClient) -> None:
    """A ``<script defer>`` tag references the Alpine.js CDN URL."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert ALPINE_CDN in body
    # ``defer`` is required so Alpine boots after the DOM is parsed.
    assert f'defer src="{ALPINE_CDN}"' in body


@pytest.mark.asyncio
async def test_index_loads_tailwind_via_cdn(client: AsyncClient) -> None:
    """A ``<script>`` tag references the Tailwind Play CDN URL."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert TAILWIND_CDN in body
    assert f'src="{TAILWIND_CDN}"' in body


@pytest.mark.asyncio
async def test_index_configures_tailwind_class_based_dark_mode(
    client: AsyncClient,
) -> None:
    """Tailwind is configured with ``darkMode: 'class'`` so ``dark:`` utilities work."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert TAILWIND_CONFIG_MARKER in body
    assert TAILWIND_DARKMODE_CLASS in body, (
        "Tailwind must be configured with class-based dark mode so the "
        "`dark:` prefix on utility classes flips with the `dark` class "
        "on <html>."
    )


@pytest.mark.asyncio
async def test_index_renders_tailwind_utility_classes(client: AsyncClient) -> None:
    """Tailwind utility classes are present in the rendered markup.

    This is a smoke test that proves the template renders without
    syntax errors and that the Tailwind script tag is wired
    (otherwise a misconfigured template would still "work" but render
    no styling).
    """
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    missing = [cls for cls in EXPECTED_TAILWIND_CLASSES if cls not in body]
    assert not missing, f"Tailwind utility classes missing from body: {missing}"


# ---------------------------------------------------------------------------
# Dark mode
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_index_has_pre_paint_dark_mode_script(client: AsyncClient) -> None:
    """A pre-paint script in ``<head>`` reads ``prefers-color-scheme``.

    Without this script the page would flash the default (light) theme
    before Alpine booted and applied the ``dark`` class. The script
    must run *before* the body paints, so it lives in ``<head>`` and
    uses the synchronous pattern documented in base.html.
    """
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    # Order matters: the pre-paint script must come before Tailwind/HTMX
    # so the ``dark`` class is set before any utility class is computed.
    head_close = body.find("</head>")
    assert head_close > 0
    head = body[:head_close]

    assert PREFERS_DARK_QUERY in head, (
        "Pre-paint dark-mode script not found in <head>. "
        "It must query matchMedia('(prefers-color-scheme: dark)') "
        "before the body paints."
    )
    assert LOCALSTORAGE_KEY in head, (
        "Pre-paint dark-mode script must also read localStorage so a "
        "user's saved preference wins over the system preference."
    )


@pytest.mark.asyncio
async def test_index_registers_alpine_dark_mode_component(client: AsyncClient) -> None:
    """The ``darkMode`` Alpine component is registered via ``alpine:init``."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert "alpine:init" in body, (
        "darkMode Alpine component must be registered on the "
        "`alpine:init` event so it is available before any "
        '`x-data="darkMode"` binding on the page is evaluated.'
    )
    assert ALPINE_COMPONENT in body
    # The component must expose a ``toggle`` action bound to the
    # header button.
    assert "toggle" in body


@pytest.mark.asyncio
async def test_index_renders_dark_mode_toggle_button(client: AsyncClient) -> None:
    """The header contains a dark-mode toggle button with Alpine bindings."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert DARK_TOGGLE_TESTID in body, (
        "Header must render a button with data-testid='dark-mode-toggle'."
    )
    # The button is bound to the Alpine toggle action.
    assert "@click" in body
    # And it lives inside the header element.
    header_start = body.find("<header")
    header_end = body.find("</header>")
    assert header_start > 0 and header_end > header_start
    assert DARK_TOGGLE_TESTID in body[header_start:header_end]


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_index_renders_dashboard_content(client: AsyncClient) -> None:
    """Following the root redirect lands on the existing dashboard page."""
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert 'data-testid="dashboard-main"' in body
    assert "Upload statement" not in body


@pytest.mark.asyncio
async def test_dashboard_omits_the_shared_footer(client: AsyncClient) -> None:
    """The root redirects to the dashboard, which overrides the base footer."""
    dashboard = await client.get(INDEX_PATH, follow_redirects=True)
    assert dashboard.status_code == 200
    assert dashboard.url.path == "/dashboard"
    assert "<header" in dashboard.text and "</header>" in dashboard.text
    assert "<footer" not in dashboard.text and "</footer>" not in dashboard.text

    shared = await client.get("/cards")
    assert shared.status_code == 200
    assert "<header" in shared.text and "</header>" in shared.text
    assert "<footer" in shared.text and "</footer>" in shared.text


# ---------------------------------------------------------------------------
# Cross-cutting
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_index_uses_settings_app_name(
    client: AsyncClient, test_settings: Settings, app_under_test: FastAPI
) -> None:
    """The page reflects the configured ``APP_NAME`` end-to-end.

    This guards against the template hard-coding "finhealth" — the
    value must come from ``app.state.settings.APP_NAME`` so a custom
    name in ``.env`` is honoured.
    """
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert test_settings.APP_NAME in body
    # And the app instance really did receive the test settings.
    assert app_under_test.state.settings.APP_NAME == test_settings.APP_NAME


@pytest.mark.asyncio
async def test_index_html_matches_version_agnostic(
    client: AsyncClient,
) -> None:
    """The rendered page does not include the Python ``__version__`` string.

    Versioning belongs in the API (the ``/health`` endpoint) and in the
    OpenAPI document, not in the HTML body. This test pins that
    contract: a future change that accidentally leaks the Python
    version into the template will fail loudly.
    """
    body = (await client.get(INDEX_PATH, follow_redirects=True)).text

    assert __version__ not in body


# ---------------------------------------------------------------------------
# Redirect
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_root_redirects_to_dashboard(client: AsyncClient) -> None:
    """``GET /`` returns 307 with a ``Location`` header pointing at ``/dashboard``."""
    response = await client.get(INDEX_PATH, follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == "/dashboard"


@pytest.mark.asyncio
async def test_upload_page_is_removed(client: AsyncClient) -> None:
    """The retired ``/upload`` page is no longer served."""
    response = await client.get("/upload", follow_redirects=False)

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_navigation_has_no_upload_links(client: AsyncClient) -> None:
    """Shared and dashboard navigation no longer link to the retired upload page."""
    for path in (INDEX_PATH, "/transactions", "/dashboard"):
        response = await client.get(path, follow_redirects=True)
        assert response.status_code == 200
        body = response.text
        assert 'href="/upload"' not in body
        assert "Cargar cartola" not in body
        assert "Upload statement" not in body


# ---------------------------------------------------------------------------
# File-level sanity check (cheap regression guard)
# ---------------------------------------------------------------------------


def test_templates_directory_contains_required_templates() -> None:
    """The template files exist on disk where the router expects them.

    The required base, dashboard, transactions, and partial
    templates are present. A missing template would surface at
    import time (the router's ``Jinja2Templates`` initialisation
    would fail), but a static check makes the failure obvious to
    a developer reading the file tree.
    """
    # Resolve from this file's location — same convention as the
    # router — so the test does not depend on the working directory.
    templates_dir = Path(__file__).resolve().parent.parent / "app" / "web" / "templates"

    assert templates_dir.is_dir(), f"Templates directory missing: {templates_dir}"
    assert (templates_dir / "base.html").is_file(), "base.html missing"
    assert (templates_dir / "dashboard.html").is_file(), "dashboard.html missing"
    assert (templates_dir / "transactions.html").is_file(), "transactions.html missing"
    assert (templates_dir / "cards.html").is_file(), "cards.html missing"
    assert (templates_dir / "partials" / "transactions_table.html").is_file(), (
        "partials/transactions_table.html missing"
    )


def test_templates_do_not_link_to_upload() -> None:
    """Shared templates no longer expose the retired upload entry point."""
    templates_dir = Path(__file__).resolve().parent.parent / "app" / "web" / "templates"

    for name in ("base.html", "dashboard.html"):
        source = (templates_dir / name).read_text(encoding="utf-8")
        assert 'href="/upload"' not in source
        assert "Cargar cartola" not in source
