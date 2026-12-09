"""Selection and range policy tests for dashboard hardening."""

from datetime import date

import pytest

from app.services.dashboard_selection import (
    DashboardSelection,
    RangeMode,
    YearMonth,
    format_window_label,
    from_api_range,
    inclusive_day_count,
    parse_selection,
    range_mode_options,
    resolve_window,
)


def test_resolver_ytd_all_time_and_api_zero_mapping() -> None:
    """Threat matrix: YTD, all-time and API range=0 semantics stay explicit."""
    period = YearMonth.parse("2026-07")

    ytd = DashboardSelection(period=period, card_id="all", range_mode=RangeMode.ytd())
    assert resolve_window(ytd, today=date(2026, 7, 15), earliest=None) == (
        date(2026, 1, 1),
        date(2026, 7, 31),
    )

    all_time = DashboardSelection(period=period, card_id="all", range_mode=RangeMode.all_time())
    assert resolve_window(all_time, today=date(2026, 7, 15), earliest=date(2025, 2, 10)) == (
        date(2025, 2, 1),
        date(2026, 7, 31),
    )

    assert from_api_range(0) == RangeMode.all_time()


@pytest.mark.parametrize("raw", ["2026-7", "2026-13", "bad"])
def test_selection_rejects_malformed_period(raw: str) -> None:
    """Threat matrix: malformed periods are rejected before route composition."""
    with pytest.raises(ValueError, match="period"):
        YearMonth.parse(raw)


def test_parse_selection_accepts_documented_web_modes() -> None:
    """Web selection supports current, rolling, YTD, and all-time modes."""
    assert (
        parse_selection(period="2026-07", card_id="all", range_mode="current").range_mode
        == RangeMode.current()
    )
    assert parse_selection(
        period="2026-07", card_id="all", range_mode="rolling_6"
    ).range_mode == RangeMode.rolling(6)
    assert (
        parse_selection(period="2026-07", card_id="all", range_mode="ytd").range_mode
        == RangeMode.ytd()
    )
    assert (
        parse_selection(period="2026-07", card_id="all", range_mode="all_time").range_mode
        == RangeMode.all_time()
    )


def test_labels_are_dynamic() -> None:
    """Selection labels come from the selected month, card and range mode."""
    selection = DashboardSelection(
        period=YearMonth.parse("2026-07"),
        card_id="all",
        range_mode=RangeMode.rolling(12),
    )

    labels = selection.labels(card_name="Todas")

    assert labels.period_label == "July 2026"
    assert labels.card_label == "Todas"
    assert labels.range_label == "Últimos 12 meses"


def test_range_options_are_spanish_user_copy() -> None:
    """Range picker copy follows the dashboard's Spanish (Chile) UI language."""
    options = dict(range_mode_options())
    assert options == {
        "current": "Mes seleccionado",
        "rolling_3": "Últimos 3 meses",
        "rolling_6": "Últimos 6 meses",
        "rolling_12": "Últimos 12 meses",
        "ytd": "Año a la fecha",
        "all_time": "Histórico completo",
    }


def test_window_label_names_the_resolved_span_not_the_selected_month() -> None:
    """All-time and multi-month windows must not be labelled with a single month."""
    period = YearMonth.parse("2026-07")

    current = DashboardSelection(period=period, card_id="all", range_mode=RangeMode.current())
    current_window = resolve_window(current, today=date(2026, 7, 15), earliest=None)
    assert format_window_label(*current_window) == "Julio 2026"

    all_time = DashboardSelection(period=period, card_id="all", range_mode=RangeMode.all_time())
    all_time_window = resolve_window(all_time, today=date(2026, 7, 15), earliest=date(2025, 3, 5))
    assert format_window_label(*all_time_window) == "mar 2025 a jul 2026"

    ytd = DashboardSelection(period=period, card_id="all", range_mode=RangeMode.ytd())
    assert format_window_label(*resolve_window(ytd, today=date(2026, 7, 15), earliest=None)) == (
        "ene 2026 a jul 2026"
    )

    rolling = DashboardSelection(period=period, card_id="all", range_mode=RangeMode.rolling(3))
    assert format_window_label(
        *resolve_window(rolling, today=date(2026, 7, 15), earliest=None)
    ) == ("may 2026 a jul 2026")


def test_inclusive_day_count_spans_whole_selected_range() -> None:
    """Daily averages divide by every calendar day from window start through end, inclusive."""
    assert inclusive_day_count(date(2026, 7, 1), date(2026, 7, 31)) == 31
    assert inclusive_day_count(date(2026, 5, 1), date(2026, 7, 31)) == 92
    assert inclusive_day_count(date(2025, 3, 1), date(2026, 7, 31)) == 518
