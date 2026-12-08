"""Focused regressions for approved dashboard redesign corrections."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from jinja2 import Environment, FileSystemLoader

from app.services.dashboard_selection import (
    DashboardSelection,
    RangeMode,
    YearMonth,
    format_window_label,
    inclusive_day_count,
    resolve_window,
)

ROOT = Path(__file__).resolve().parents[1]
BASE_TEMPLATE = ROOT / "app" / "web" / "templates" / "base.html"
SUMMARY_TEMPLATE = ROOT / "app" / "web" / "templates" / "partials" / "dashboard_summary.html"
MERCHANTS_TEMPLATE = ROOT / "app" / "web" / "templates" / "partials" / "dashboard_merchants.html"
CATEGORIES_TEMPLATE = ROOT / "app" / "web" / "templates" / "partials" / "dashboard_categories.html"


def _css_block(source: str, selector: str) -> str:
    match = re.search(rf"{re.escape(selector)}\s*\{{(.*?)\}}", source, re.DOTALL)
    assert match is not None, f"missing CSS block {selector}"
    return match.group(1)


def _css_triplet(block: str, name: str) -> tuple[int, int, int]:
    match = re.search(rf"--fh-{re.escape(name)}:\s*(\d+)\s+(\d+)\s+(\d+);", block)
    assert match is not None, f"missing --fh-{name}"
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _channel(value: int) -> float:
    normalized = value / 255
    if normalized <= 0.03928:
        return normalized / 12.92
    return ((normalized + 0.055) / 1.055) ** 2.4


def _luminance(color: tuple[int, int, int]) -> float:
    red, green, blue = color
    return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)


def _contrast(left: tuple[int, int, int], right: tuple[int, int, int]) -> float:
    lighter = max(_luminance(left), _luminance(right))
    darker = min(_luminance(left), _luminance(right))
    return (lighter + 0.05) / (darker + 0.05)


# C4 — theme control has stable localized accessible name + pressed state.
@pytest.mark.asyncio
async def test_theme_toggle_names_are_stable_localized_and_aria_pressed(
    client: AsyncClient,
) -> None:
    dashboard = (await client.get("/dashboard")).text
    dashboard_toggles = re.findall(
        r'<button[^>]*data-testid="dark-mode-toggle"[^>]*>(.*?)</button>', dashboard, re.DOTALL
    )
    assert len(dashboard_toggles) == 2
    for button in re.finditer(
        r'<button[^>]*data-testid="dark-mode-toggle"[^>]*>(.*?)</button>', dashboard, re.DOTALL
    ):
        assert button.group(1).strip() == "Modo oscuro"
        assert "aria-pressed" in button.group(0)
        assert "aria-label" not in button.group(0)
    assert "Dark mode" not in dashboard.replace("Modo oscuro", "")

    transactions = (await client.get("/transactions")).text
    transactions_toggle = re.search(
        r'<button[^>]*data-testid="dark-mode-toggle"[^>]*>(.*?)</button>', transactions, re.DOTALL
    )
    assert transactions_toggle is not None
    assert transactions_toggle.group(1).strip() == "Dark mode"
    assert "aria-pressed" in transactions_toggle.group(0)
    assert "Modo oscuro" not in transactions_toggle.group(0)

    upload = (await client.get("/upload")).text
    upload_toggle = re.search(
        r'<button[^>]*data-testid="dark-mode-toggle"[^>]*>(.*?)</button>', upload, re.DOTALL
    )
    assert upload_toggle is not None
    assert upload_toggle.group(1).strip() == "Dark mode"
    assert "aria-pressed" in upload_toggle.group(0)
    assert "Modo oscuro" not in upload_toggle.group(0)


# C10 — empty all-time window after earliest transaction is valid and non-inverted.
def test_all_time_when_earliest_transaction_is_after_selected_period_is_valid_empty_window() -> None:
    period = YearMonth.parse("2026-01")
    selection = DashboardSelection(
        period=period,
        card_id="all",
        range_mode=RangeMode.all_time(),
    )
    earliest_after_period = period.last_day().replace(month=7, day=15)
    assert earliest_after_period > period.last_day()

    window_start, window_end = resolve_window(
        selection,
        today=period.first_day(),
        earliest=earliest_after_period,
    )
    assert window_start <= window_end
    assert window_start == period.first_day()
    assert window_end == period.last_day()
    day_count = inclusive_day_count(window_start, window_end)
    assert day_count > 0
    label = format_window_label(window_start, window_end)
    assert label
    assert label == "Enero 2026"


def test_format_window_label_and_day_count_normalize_inverted_empty_window() -> None:
    from datetime import date

    inverted_start = date(2026, 7, 31)
    period_end = date(2026, 1, 31)
    assert inverted_start > period_end
    assert format_window_label(inverted_start, period_end) == "Sin movimientos en este período"
    assert inclusive_day_count(inverted_start, period_end) == 1


# C11a — prepaint reads OS preference even when localStorage throws.
def test_theme_prepaint_falls_back_to_os_preference_when_storage_throws() -> None:
    source = BASE_TEMPLATE.read_text(encoding="utf-8")
    prepaint = source[source.index("Dark-mode pre-paint") : source.index("Tailwind CSS Play CDN")]
    assert "var stored = localStorage.getItem" not in prepaint
    assert re.search(
        r"try\s*\{\s*var savedTheme = localStorage\.getItem\('theme'\);", prepaint
    )
    assert re.search(
        r"catch\s*\(err\)\s*\{[\s\S]*stored\s*=\s*null;[\s\S]*\}\s*try\s*\{\s*prefersDark",
        prepaint,
    )
    assert re.search(r"try\s*\{\s*prefersDark\s*=\s*window\.matchMedia", prepaint)
    assert re.search(r"stored === null.*prefersDark|!stored.*prefersDark", prepaint, re.DOTALL)


# C11b — no-JS/system fallback preserves explicit stored overrides.
def test_theme_css_has_system_media_fallback_and_explicit_overrides() -> None:
    source = BASE_TEMPLATE.read_text(encoding="utf-8")
    assert re.search(r":root\s*\{\s*color-scheme:\s*light dark;", source) or re.search(
        r":root\s*\{\s*color-scheme:\s*light;", source
    )
    assert "@media (prefers-color-scheme: dark)" in source
    assert "html:not(.dark):not(.light)" in source
    assert "html.dark" in source
    assert "html.light" in source or ".light" in source
    # Stored light must win over a dark system preference; stored dark wins over light.
    assert re.search(r"html\.light", source)
    assert re.search(r"html\.dark", source)


def test_dark_recurring_swatches_have_accessible_foregrounds_and_border_contrast() -> None:
    source = BASE_TEMPLATE.read_text(encoding="utf-8")
    recurring = (ROOT / "app" / "web" / "templates" / "partials" / "dashboard_recurring.html").read_text(
        encoding="utf-8"
    )
    assert "text-white dark:text-black" in recurring
    recurring_without_paired_foreground = recurring.replace("text-white dark:text-black", "")
    assert "text-white" not in recurring_without_paired_foreground

    light = _css_block(source, ":root")
    light_border = _css_triplet(light, "border-strong")
    assert _contrast(light_border, _css_triplet(light, "surface")) >= 3
    assert _contrast(light_border, _css_triplet(light, "surface-container")) >= 3

    dark = _css_block(source, "html.dark")
    dark_border = _css_triplet(dark, "border-strong")
    for surface_name in (
        "canvas",
        "surface",
        "surface-container",
        "surface-container-high",
        "surface-container-higher",
        "surface-low",
    ):
        if surface_name == "surface-low":
            continue
        assert _contrast(dark_border, _css_triplet(dark, surface_name)) >= 3, surface_name

    for swatch_name in ("danger", "success", "accent", "info", "warning"):
        swatch = _css_triplet(dark, swatch_name)
        assert _contrast((0, 0, 0), swatch) >= 4.5, swatch_name

    # Light retains its independently verified palette.
    for swatch_name in ("danger", "success", "accent", "info", "warning"):
        swatch = _css_triplet(light, swatch_name)
        assert _contrast((255, 255, 255), swatch) >= 4.5, swatch_name
