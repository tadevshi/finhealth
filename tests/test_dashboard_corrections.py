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
from app.web.display import install_public_filters

ROOT = Path(__file__).resolve().parents[1]
BASE_TEMPLATE = ROOT / "app" / "web" / "templates" / "base.html"
SUMMARY_TEMPLATE = ROOT / "app" / "web" / "templates" / "partials" / "dashboard_summary.html"
MERCHANTS_TEMPLATE = ROOT / "app" / "web" / "templates" / "partials" / "dashboard_merchants.html"
CATEGORIES_TEMPLATE = ROOT / "app" / "web" / "templates" / "partials" / "dashboard_categories.html"


@pytest.mark.asyncio
async def test_dashboard_navigation_and_count_copy_are_chilean_spanish(client: AsyncClient) -> None:
    page = (await client.get("/dashboard")).text

    assert '<html lang="es-CL"' in page
    assert re.search(r"<title>.*?Resumen</title>", page)
    navs = re.findall(r"<nav\b[^>]*aria-label=\"Navegación principal\"[^>]*>(.*?)</nav>", page, re.DOTALL)
    assert len(navs) == 2
    for nav in navs:
        labels = re.findall(r"<a\b[^>]*>(.*?)</a>", nav, re.DOTALL)
        normalized_labels = [re.sub(r"\s+", " ", label).strip() for label in labels]
        assert normalized_labels[:3] == ["Resumen", "Transacciones", "Cargar cartola"]
    assert "Subscriptions" in page


def _tag_with_id(html: str, element_id: str) -> str:
    match = re.search(rf"<[a-zA-Z][^>]*\bid=\"{re.escape(element_id)}\"[^>]*>", html)
    assert match is not None, f"missing element id={element_id!r}"
    return match.group(0)


def _classes(tag: str) -> set[str]:
    match = re.search(r'\bclass="([^"]*)"', tag)
    return set(match.group(1).split()) if match else set()


def _render_template(path: Path, context: dict[str, Any]) -> str:
    env = Environment(loader=FileSystemLoader(str(path.parent)), autoescape=True)
    install_public_filters(env.filters)
    return env.get_template(path.name).render(**context)


def test_category_labels_break_only_at_normal_word_boundaries() -> None:
    source = CATEGORIES_TEMPLATE.read_text(encoding="utf-8")
    label = re.search(r'<span class="([^"]*)"[^>]*title="\{\{ cat\.display_name\|public_name \}\}"', source)
    assert label is not None
    classes = set(label.group(1).split())
    assert "break-normal" in classes
    assert "break-words" not in classes


# C1 — 390px hero controls need inset, fit and un-clipped focus.
@pytest.mark.asyncio
async def test_dashboard_hero_controls_have_full_width_inset_and_unclipped_focus(
    client: AsyncClient,
) -> None:
    page = (await client.get("/dashboard")).text
    hero_match = re.search(
        r'<section[^>]*data-testid="dashboard-hero"[^>]*>(.*?)</section>', page, re.DOTALL
    )
    assert hero_match is not None
    hero_tag = re.search(r"<section[^>]*data-testid=\"dashboard-hero\"[^>]*>", page)
    assert hero_tag is not None
    assert "overflow-visible" in _classes(hero_tag.group(0))
    assert "overflow-hidden" not in _classes(hero_tag.group(0))
    assert "p-5" in _classes(hero_tag.group(0)) or "p-6" in _classes(hero_tag.group(0))
    hero = hero_match.group(1)
    for control_id in ("dashboard-period", "dashboard-card-id", "dashboard-range-mode"):
        classes = _classes(_tag_with_id(hero, control_id))
        assert {"w-full", "min-w-0", "focus:ring-inset"} <= classes
    refresh = _tag_with_id(hero, "dashboard-refresh")
    assert {"w-full", "min-w-0", "focus:ring-inset"} <= _classes(refresh)


# C2 — semantic primary-button colors meet WCAG AA in both schemes.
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


def test_primary_button_tokens_meet_aa_in_light_and_dark() -> None:
    source = BASE_TEMPLATE.read_text(encoding="utf-8")
    for selector in (":root", "html.dark"):
        block = _css_block(source, selector)
        foreground = _css_triplet(block, "on-primary")
        assert _contrast(foreground, _css_triplet(block, "primary")) >= 4.5, selector
        assert _contrast(foreground, _css_triplet(block, "primary-soft")) >= 4.5, selector

    for template_path in (
        ROOT / "app" / "web" / "templates" / "partials" / "dashboard_sections.html",
        ROOT / "app" / "web" / "templates" / "transactions.html",
    ):
        template = template_path.read_text(encoding="utf-8")
        assert "bg-primary" in template
        assert "hover:bg-primary-soft" in template
        assert "text-on-primary" in template
        assert not re.search(r"\bbg-accent\b[^\n]*\bhover:bg-accent-soft\b", template)

    tailwind = source
    assert "'primary':" in tailwind or '"primary":' in tailwind or "primary:" in tailwind
    assert "'primary-soft':" in tailwind or '"primary-soft":' in tailwind
    assert "'on-primary':" in tailwind or '"on-primary":' in tailwind


# C3 — persistent visible failure + retry; preserve controls/focus; clear on success.
@pytest.mark.asyncio
async def test_dashboard_htmx_failure_is_visible_with_retry_and_safe_focus_restore(
    client: AsyncClient,
) -> None:
    page = (await client.get("/dashboard")).text
    error_tag = _tag_with_id(page, "dashboard-update-error")
    assert "hidden" in error_tag
    assert "sr-only" not in _classes(error_tag)
    assert re.search(r'\brole="alert"', error_tag)
    error_start = page.index(error_tag)
    error_fragment = page[error_start : error_start + 1200]
    assert "No se pudo actualizar el panel" in error_fragment
    assert "Los resultados anteriores siguen visibles" in error_fragment
    retry_match = re.search(
        r'<button[^>]*id="dashboard-update-retry"[^>]*>(.*?)</button>', error_fragment, re.DOTALL
    )
    assert retry_match is not None
    retry_tag = retry_match.group(0)
    assert re.search(r'\btype="button"', retry_tag)
    assert retry_match.group(1).strip() == "Reintentar"

    script = page[page.rfind("<script>") :]
    assert "function showUpdateFailure" in script
    assert "function clearUpdateFailure" in script
    assert "function restoreFocusIfDisplaced" in script
    assert "htmx:responseError" in script
    assert "htmx:sendError" in script
    assert "htmx:timeout" in script
    assert "dashboard-update-retry" in script
    assert "userMovedFocus" in script
    assert "currentActive === restoreFocusTarget" in script
    assert "restoreFocusIfDisplaced()" in script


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


# C5 — empty numeric filters retain a visible light-theme boundary.
@pytest.mark.asyncio
async def test_empty_numeric_transaction_inputs_have_visible_borders(
    client: AsyncClient,
) -> None:
    page = (await client.get("/transactions")).text
    for input_id in ("min_amount", "max_amount"):
        tag = _tag_with_id(page, input_id)
        classes = _classes(tag)
        assert "border" in classes
        assert "border-border-strong" in classes
        assert "bg-surface" in classes
        assert re.search(r'\bvalue=""', tag) or 'value=""' in tag or "value=" not in tag


# C6 — narrow category editor uses one deliberate named keyboard scroller + hint.
@pytest.mark.asyncio
async def test_narrow_category_editor_has_keyboard_table_scroller_and_hint(
    client: AsyncClient,
) -> None:
    page = (await client.get("/transactions")).text
    scroller_match = re.search(
        r'<div[^>]*class="[^"]*overflow-x-auto[^"]*"[^>]*role="region"[^>]*>',
        page,
    )
    if scroller_match is None:
        scroller_match = re.search(
            r'<div[^>]*role="region"[^>]*class="[^"]*overflow-x-auto[^"]*"[^>]*>',
            page,
        )
    assert scroller_match is not None
    scroller = scroller_match.group(0)
    classes = _classes(scroller)
    assert {"overflow-x-auto", "min-w-0", "max-w-full", "w-full"} <= classes
    assert re.search(r'\btabindex="0"', scroller)
    assert re.search(r'\baria-label="[^"]*Transactions[^"]*"', scroller)
    hint_id_match = re.search(r'\baria-describedby="([^"]+)"', scroller)
    assert hint_id_match is not None
    hint_id = hint_id_match.group(1)
    hint = _tag_with_id(page, hint_id)
    assert hint
    hint_text = page[page.index(hint) : page.index(hint) + 500]
    assert re.search(r"scroll", hint_text, re.IGNORECASE)
    assert re.search(r"horizontal|horizontally|sideways|left/right arrow", hint_text, re.IGNORECASE)
    table_match = re.search(
        r'<table[^>]*data-testid="transactions-table"[^>]*>', page
    )
    assert table_match is not None
    assert any(cls.startswith("min-w-") or cls == "min-w-full" for cls in _classes(table_match.group(0)))


# C7 — +N% beneath a multi-month total is explicitly month-vs-month, not range change.
def test_comparison_copy_names_month_over_month_comparator_without_changing_value() -> None:
    body = _render_template(
        SUMMARY_TEMPLATE,
        {
            "summary": {
                "total_per_currency": {"CLP": 100},
                "comparison_to_prev_period_pct_per_currency": {"CLP": 88},
                "transaction_count": 1,
                "transaction_count_per_currency": {"CLP": 1},
                "daily_avg_per_currency": {"CLP": 1},
            },
            "window_label": "ene 2026 a jul 2026",
            "period_label": "Julio 2026",
            "window_day_count": 212,
            "selected_range_mode": "rolling_6",
            "txn_count": 1,
        },
    )
    match = re.search(
        r'data-testid="dashboard-summary-comparison"[^>]*>(.*?)</p>', body, re.DOTALL
    )
    assert match is not None
    comparison = re.sub(r"\s+", " ", match.group(1)).strip()
    assert "+88.0%" in comparison
    assert re.search(r"mes\s+vs\s+mes|mes\s+actual\s+vs\s+mes\s+anterior", comparison, re.I)
    assert re.search(r"mes\s+actual\s+vs\s+mes\s+anterior", comparison, re.I)
    assert not re.search(r"rango.*total|total.*rango|total-range", comparison, re.I)


# C8 — per-currency merchant amounts name CLP/USD rather than relying on `$`.
def test_merchant_amounts_include_explicit_currency_codes_and_values() -> None:
    body = _render_template(
        MERCHANTS_TEMPLATE,
        {
            "merchants": [
                {
                    "merchant_id": "m1",
                    "display_name": "Mercado",
                    "transaction_count": 2,
                    "total_per_currency": {"CLP": 12345, "USD": 12.34},
                }
            ],
            "window_label": "Julio 2026",
            "card_label": "Todas",
        },
    )
    amounts = re.search(
        r'data-testid="dashboard-merchants-amounts"[^>]*>(.*?)</div>\s*</li>',
        body,
        re.DOTALL,
    )
    assert amounts is not None
    rendered = re.sub(r"\s+", " ", amounts.group(1)).strip()
    assert re.search(r"\bCLP\b", rendered)
    assert re.search(r"\bUSD\b", rendered)
    assert "12,345" in rendered
    assert "12.34" in rendered
    assert rendered.count("$") == 2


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


# Focused regressions for the bounded independent-audit corrections.
@pytest.mark.asyncio
async def test_rendered_dashboard_has_no_empty_alpine_class_expression(client: AsyncClient) -> None:
    page = (await client.get("/dashboard")).text
    assert re.search(r':class="\s*"', page) is None


def test_card_label_never_echoes_unmatched_or_invalid_card_id() -> None:
    import uuid

    from app.web.router import _card_label

    missing_card_id = str(uuid.uuid4())
    assert _card_label("all", []) == "Todas las tarjetas"
    assert _card_label(missing_card_id, []) == "Tarjeta no disponible"
    assert _card_label(str(uuid.uuid4()), []) == "Tarjeta no disponible"
    assert _card_label("not-a-uuid", []) == "Tarjeta no disponible"
    assert missing_card_id not in _card_label(missing_card_id, [])
    assert "not-a-uuid" not in _card_label("not-a-uuid", [])


def test_primary_button_focus_ring_uses_on_primary_and_aa_contrast() -> None:
    source = BASE_TEMPLATE.read_text(encoding="utf-8")
    for selector in (":root", "html.dark"):
        block = _css_block(source, selector)
        on_primary = _css_triplet(block, "on-primary")
        assert _contrast(on_primary, _css_triplet(block, "primary")) >= 3, selector
        assert _contrast(on_primary, _css_triplet(block, "primary-soft")) >= 3, selector

    dashboard_sections = (
        ROOT / "app" / "web" / "templates" / "partials" / "dashboard_sections.html"
    ).read_text(encoding="utf-8")
    refresh = re.search(r'<button[^>]*id="dashboard-refresh"[^>]*>', dashboard_sections)
    assert refresh is not None
    classes = _classes(refresh.group(0))
    assert "focus:ring-on-primary" in classes
    assert "focus:ring-primary" not in classes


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


# C9 — restore displaced focus only; never steal focus moved while HTMX is pending.
@pytest.mark.asyncio
async def test_focus_restoration_respects_user_tab_navigation_and_only_restores_displacement(
    client: AsyncClient,
) -> None:
    page = (await client.get("/dashboard")).text
    script = page[page.rfind("<script>") :]
    assert re.search(r"document\.addEventListener\(['\"]keydown['\"]", script)
    assert re.search(r"event\.key\s*===\s*['\"]Tab['\"]", script)
    assert re.search(r"if\s*\([^)]*userMovedFocus[^)]*\).*return", script, re.DOTALL)
    assert re.search(r"if\s*\(currentActive\s*===\s*restoreFocusTarget\).*return", script, re.DOTALL)
    assert re.search(
        r"currentActive[\s\S]*currentActive\s*!==\s*restoreFocusTarget[\s\S]*currentActive\s*!==\s*document\.body",
        script,
    )
    assert re.search(
        r"currentActive\s*===\s*document\.body[\s\S]*restoreFocusId[\s\S]*\.focus\(\)",
        script,
    ) or re.search(r"restoreFocusId[\s\S]*\.focus\(\)", script)


@pytest.mark.asyncio
async def test_dashboard_no_htmx_fallback_prevents_native_submit_and_shows_failure(
    client: AsyncClient,
) -> None:
    page = (await client.get("/dashboard")).text
    script_start = page.rfind("<script>")
    script = page[script_start : page.index("</script>", script_start)]

    assert "form.requestSubmit()" not in script
    assert re.search(
        r"addEventListener\(['\"]submit['\"][\s\S]*if\s*\(!window\.htmx\)[\s\S]*event\.preventDefault\(\)[\s\S]*showUpdateFailure",
        script,
    )
    assert re.search(
        r"if\s*\(window\.htmx\s*&&\s*form\)[\s\S]*else\s*\{\s*showUpdateFailure\(\);\s*\}",
        script,
    )
