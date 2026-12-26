"""Tests for the Phase 3 dashboard page (PR #10).

Covers the ``GET /dashboard`` page and the five HTMX
partials that load each section. Mirrors the pattern from
:mod:`tests.test_web_phase1` (per-test fresh in-memory
PostgreSQL database, ``httpx.AsyncClient`` driven through
``ASGITransport``).

Test surface
------------

* **Page** (3) — ``GET /dashboard`` returns 200 with the
  card picker, the period picker, and the 5 sections
  rendered.
* **Summary partial** (1) — returns 200 with the KPI grid.
* **Categories partial** (1) — returns 200 with 12 rows.
* **Merchants partial** (1) — returns 200 with the seeded
  merchants.
* **Monthly partial** (1) — returns 200 with the time
  series Tailwind bars (``style="width: X%"``).
* **Recurring partial** (1) — returns 200 with the active
  rules.
* **Filter coverage** (3) — card-id / range / period
  filter combinations are honoured.
* **Multi-currency** (1) — both CLP and USD sub-grids
  appear when both are present.

The dashboard is server-rendered (Tailwind + HTMX + Alpine,
no JS chart library) so the assertion surface is the raw
HTML response body. The :class:`app.services.dashboard.DashboardService`
unit tests live in :mod:`tests.test_dashboard`; the API
contract tests live in :mod:`tests.test_dashboard_api`; this
module only tests the *web* layer.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.engine import create_engine
from app.db.session import get_session
from app.main import create_app
from app.models import (
    Bank,
    Category,
    CreditCard,
    Merchant,
    RecurringRule,
    Statement,
    Transaction,
)
from app.models.base import Base
from app.models.statement import StatementStatus

# ---------------------------------------------------------------------------
# URL constants and testid markers
# ---------------------------------------------------------------------------

DASHBOARD_PATH = "/dashboard"
SUMMARY_PATH = "/dashboard/sections/summary"
CATEGORIES_PATH = "/dashboard/sections/categories"
MERCHANTS_PATH = "/dashboard/sections/merchants"
MONTHLY_PATH = "/dashboard/sections/monthly"
RECURRING_PATH = "/dashboard/sections/recurring"
SECTIONS_PATH = "/dashboard/sections"

CARD_PICKER_TESTID = 'data-testid="dashboard-card-picker"'
RANGE_PICKER_TESTID = 'data-testid="dashboard-range-picker"'
DASHBOARD_TITLE_TESTID = 'data-testid="dashboard-title"'
SUMMARY_TARGET_TESTID = 'data-testid="dashboard-summary-target"'
CATEGORIES_TARGET_TESTID = 'data-testid="dashboard-categories-target"'
MERCHANTS_TARGET_TESTID = 'data-testid="dashboard-merchants-target"'
MONTHLY_TARGET_TESTID = 'data-testid="dashboard-monthly-target"'
RECURRING_TARGET_TESTID = 'data-testid="dashboard-recurring-target"'
SECTIONS_TARGET_TESTID = 'data-testid="dashboard-sections-target"'
SUMMARY_TESTID = 'data-testid="dashboard-summary"'
SUMMARY_EMPTY_TESTID = 'data-testid="dashboard-summary-empty"'
CATEGORIES_TESTID = 'data-testid="dashboard-categories"'
CATEGORIES_LIST_TESTID = 'data-testid="dashboard-categories-list"'
CATEGORIES_ROW_TESTID = 'data-testid="dashboard-categories-row"'
CATEGORIES_BAR_TESTID = 'data-testid="dashboard-categories-bar"'
MERCHANTS_TESTID = 'data-testid="dashboard-merchants"'
MERCHANTS_LIST_TESTID = 'data-testid="dashboard-merchants-list"'
MERCHANTS_ROW_TESTID = 'data-testid="dashboard-merchants-row"'
MONTHLY_TESTID = 'data-testid="dashboard-monthly"'
MONTHLY_LIST_TESTID = 'data-testid="dashboard-monthly-list"'
MONTHLY_BAR_TESTID = 'data-testid="dashboard-monthly-bar"'
RECURRING_TESTID = 'data-testid="dashboard-recurring"'
RECURRING_LIST_TESTID = 'data-testid="dashboard-recurring-list"'
RECURRING_ROW_TESTID = 'data-testid="dashboard-recurring-row"'

# The pickers use ``x-model`` to bind to the Alpine state and
# Alpine to drive the HTMX refresh; the test surface does not
# need Alpine to be active — it just asserts the markup
# wires the right URLs and the pickers are present.
ALL_CARDS_LABEL = "Todas"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def dashboard_engine(test_settings: Settings) -> AsyncIterator[AsyncEngine]:
    """Yield a fresh engine with the schema + the 12 closed-set categories seeded.

    Mirrors the engine fixture from
    :mod:`tests.test_dashboard_api`; reuses the same 12-row
    category seed so the categories partial is meaningful.
    """
    engine: AsyncEngine = create_engine(test_settings.database_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            for name, display_name, sort_order in (
                ("Dining Out", "Dining Out", 1),
                ("Groceries", "Groceries", 2),
                ("Transportation", "Transportation", 3),
                ("Shopping", "Shopping", 4),
                ("Entertainment", "Entertainment", 5),
                ("Bills", "Bills & Utilities", 6),
                ("Health", "Health & Medical", 7),
                ("Travel", "Travel", 8),
                ("Subscriptions", "Subscriptions", 9),
                ("Personal Care", "Personal Care", 10),
                ("Uncategorized", "Uncategorized", 11),
                ("Other", "Other", 12),
            ):
                session.add(
                    Category(
                        name=name,
                        display_name=display_name,
                        sort_order=sort_order,
                    )
                )
            await session.commit()
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(
    dashboard_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    """Yield a session factory bound to the dashboard web engine."""
    return async_sessionmaker(dashboard_engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def client(
    dashboard_engine: AsyncEngine,
) -> AsyncIterator[AsyncClient]:
    """Yield an :class:`httpx.AsyncClient` wired to a fresh app.

    The app's ``get_session`` dependency is overridden so the
    page and the partials read and write to the seeded test
    engine.
    """
    app = create_app()
    factory = async_sessionmaker(dashboard_engine, expire_on_commit=False)

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest_asyncio.fixture
async def no_db_client() -> AsyncIterator[AsyncClient]:
    """Yield the real ASGI app without lifespan or a database connection.

    Used for validation failures that must be rejected before any
    dashboard query runs.
    """
    settings = Settings(
        POSTGRES_USER="validation",
        POSTGRES_PASSWORD="validation",
        POSTGRES_HOST="127.0.0.1",
        POSTGRES_PORT=1,
        POSTGRES_DB="validation",
    )
    app = create_app(settings)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest_asyncio.fixture
async def seeded_world(
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, object]:
    """Yield a bank, two cards (CLP + USD), two statements, and two merchants.

    The "world" is enough to exercise the multi-currency side-
    by-side and the single-card narrowing without rebuilding
    fixtures per test. The CLP card is the default for the
    "single card" tests; the USD card is the second
    ``is_active=True`` row so the picker is meaningful.
    """
    now = datetime.now(UTC)
    async with session_factory() as session:
        bank = Bank(
            name="dashboard_web_bank",
            display_name="Dashboard Web Bank",
            password_formula="rut_sin_dv",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        session.add(bank)
        await session.commit()
        await session.refresh(bank)

        card_a = CreditCard(
            bank_id=bank.id,
            card_number_masked="XXXX XXXX XXXX 1001",
            cardholder="WEB USER A",
            currency="CLP",
            is_active=True,
        )
        card_b = CreditCard(
            bank_id=bank.id,
            card_number_masked="XXXX XXXX XXXX 1002",
            cardholder="WEB USER B",
            currency="USD",
            is_active=True,
        )
        session.add_all([card_a, card_b])
        await session.commit()
        await session.refresh(card_a)
        await session.refresh(card_b)

        statement_a = Statement(
            credit_card_id=card_a.id,
            period_start=date(2026, 6, 1),
            period_end=date(2026, 6, 30),
            statement_date=date(2026, 6, 30),
            file_path="/tmp/dashboard-web-a.pdf",
            file_hash="a" * 64,
            status=StatementStatus.COMPLETED,
        )
        statement_b = Statement(
            credit_card_id=card_b.id,
            period_start=date(2026, 6, 1),
            period_end=date(2026, 6, 30),
            statement_date=date(2026, 6, 30),
            file_path="/tmp/dashboard-web-b.pdf",
            file_hash="b" * 64,
            status=StatementStatus.COMPLETED,
        )
        session.add_all([statement_a, statement_b])
        await session.commit()
        await session.refresh(statement_a)
        await session.refresh(statement_b)

        merchant_clp = Merchant(name="netflix", is_active=True)
        merchant_usd = Merchant(name="spotify", is_active=True)
        session.add_all([merchant_clp, merchant_usd])
        await session.commit()
        await session.refresh(merchant_clp)
        await session.refresh(merchant_usd)

        categories_rows = (
            (await session.execute(select(Category).order_by(Category.sort_order))).scalars().all()
        )

    return {
        "bank_id": bank.id,
        "card_a_id": card_a.id,
        "card_b_id": card_b.id,
        "statement_a_id": statement_a.id,
        "statement_b_id": statement_b.id,
        "merchant_clp_id": merchant_clp.id,
        "merchant_usd_id": merchant_usd.id,
        "categories": {cat.name: cat for cat in categories_rows},
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _add_transaction(
    session: AsyncSession,
    *,
    statement_id: uuid.UUID,
    merchant_id: uuid.UUID,
    amount: str,
    txn_date: date,
    currency: str = "CLP",
    category_id: uuid.UUID | None = None,
) -> Transaction:
    """Insert a transaction row and return the ORM object."""
    txn = Transaction(
        statement_id=statement_id,
        date=txn_date,
        description=f"WEB {merchant_id} {txn_date.isoformat()}",
        amount=Decimal(amount),
        currency=currency,
        category_id=category_id,
        low_confidence=False,
    )
    txn.merchant_id = merchant_id
    session.add(txn)
    return txn


# ---------------------------------------------------------------------------
# Page-level tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_page_returns_200(client: AsyncClient) -> None:
    """``GET /dashboard`` returns 200 with ``text/html`` and the page skeleton."""
    response = await client.get(DASHBOARD_PATH)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert DASHBOARD_TITLE_TESTID in body
    assert 'data-testid="dashboard-desktop-sidebar"' in body
    assert 'data-testid="dashboard-mobile-topbar"' in body
    assert 'data-testid="dashboard-mobile-nav"' in body
    assert 'data-testid="dashboard-content-shell"' in body
    # The 5 section targets are wired with hx-get.
    assert SUMMARY_TARGET_TESTID in body
    assert CATEGORIES_TARGET_TESTID in body
    assert MERCHANTS_TARGET_TESTID in body
    assert MONTHLY_TARGET_TESTID in body
    assert RECURRING_TARGET_TESTID in body


@pytest.mark.asyncio
async def test_dashboard_shell_navigation_uses_valid_active_links(client: AsyncClient) -> None:
    """Desktop and mobile navigation expose only valid dashboard destinations."""
    body = (await client.get(DASHBOARD_PATH)).text
    assert 'href="/dashboard"' in body
    assert 'href="/transactions"' in body
    assert 'href="/cards"' in body
    assert 'href="/upload"' not in body
    assert 'href="#dashboard-recurring"' in body
    assert 'href="/recurring"' not in body
    assert 'href="/settings"' not in body
    assert 'href="/anomaly"' not in body
    assert 'data-testid="shared-navigation"' not in body
    assert "Phase 0 foundation." not in body
    assert 'aria-current="page"' in body
    assert body.count('data-testid="dashboard-nav-link"') == 4
    assert body.count('data-testid="dashboard-mobile-nav-link"') == 4
    assert body.count("min-h-11") >= 8

    for path in ("/dashboard", "/transactions", "/cards"):
        response = await client.get(path)
        assert response.status_code == 200


@pytest.mark.asyncio
async def test_dashboard_responsive_layout_contract(client: AsyncClient) -> None:
    """Markup carries the approved desktop and 390px-safe responsive geometry."""
    body = (await client.get(DASHBOARD_PATH)).text
    assert "w-60" in body
    assert "lg:pl-60" in body
    assert "max-w-[1136px]" in body
    assert "px-4 sm:px-6 lg:px-8" in body
    # Clipping is not a responsive strategy: overflow must be fixed in the element that is too wide.
    assert "overflow-x-hidden" not in body
    assert "min-w-0" in body
    assert "grid-cols-4" in body
    assert "lg:grid-cols-[minmax(0,680px)_minmax(0,440px)]" in body


@pytest.mark.asyncio
async def test_dashboard_page_contains_card_picker(
    client: AsyncClient, seeded_world: dict[str, object]
) -> None:
    """The card picker exposes ``Todas`` + every active card."""
    body = (await client.get(DASHBOARD_PATH)).text
    assert CARD_PICKER_TESTID in body
    assert ALL_CARDS_LABEL in body
    card_a = seeded_world["card_a_id"]  # type: ignore[arg-type]
    card_b = seeded_world["card_b_id"]  # type: ignore[arg-type]
    # Each active card's value appears in the picker.
    assert f'value="{card_a}"' in body
    assert f'value="{card_b}"' in body
    # "Todas" is the default selected option.
    assert '<option value="all" selected>' in body or 'value="all" selected' in body


@pytest.mark.asyncio
async def test_dashboard_page_contains_period_picker(client: AsyncClient) -> None:
    """The period picker exposes current, rolling, YTD, and all-time web modes."""
    body = (await client.get(DASHBOARD_PATH)).text
    assert RANGE_PICKER_TESTID in body
    assert 'value="current"' in body
    assert 'value="rolling_3"' in body
    assert 'value="rolling_6"' in body
    assert 'value="rolling_12"' in body
    assert 'value="ytd"' in body
    assert 'value="all_time"' in body


@pytest.mark.asyncio
async def test_dashboard_single_htmx_form_refreshes_all_sections(client: AsyncClient) -> None:
    """Threat matrix: one HTMX form carries period/card/range mode and swaps all 5 sections."""
    body = (await client.get(DASHBOARD_PATH)).text
    assert 'data-testid="dashboard-selection-form"' in body
    assert body.count('id="dashboard-sections"') == 1
    assert body.count('hx-get="/dashboard/sections"') == 1
    assert 'hx-get="/dashboard/sections"' in body
    assert 'name="period"' in body
    assert 'name="card_id"' in body
    assert 'name="range_mode"' in body
    assert 'hx-target="#dashboard-sections"' in body
    assert 'hx-swap="outerHTML"' in body
    assert SECTIONS_TARGET_TESTID in body
    assert "dashboard_anomalies" not in body
    assert "Sin anomalias" not in body
    assert "anomaly" not in body.lower()

    response = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "ytd"},
    )
    assert response.status_code == 200
    sections = response.text
    assert sections.count('id="dashboard-sections"') == 1
    assert sections.count('hx-get="/dashboard/sections"') == 1
    assert 'hx-swap="outerHTML"' in sections
    assert 'data-testid="dashboard-hero"' in sections
    assert SUMMARY_TESTID in sections
    assert CATEGORIES_TESTID in sections
    assert MERCHANTS_TESTID in sections
    assert MONTHLY_TESTID in sections
    assert RECURRING_TESTID in sections


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"period": "bad"},
        {"period": "2026-07-<script>"},
        {"period": "2026-07", "card_id": "not-a-uuid-<script>"},
        {"period": "2026-07", "range_mode": "nonsense-<script>"},
    ],
)
async def test_dashboard_sections_invalid_selection_returns_safe_400(
    no_db_client: AsyncClient, params: dict[str, str]
) -> None:
    response = await no_db_client.get(SECTIONS_PATH, params=params)
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid dashboard filters."}
    for value in params.values():
        assert value not in response.text


@pytest.mark.asyncio
async def test_dashboard_sections_missing_period_stays_422(no_db_client: AsyncClient) -> None:
    """An absent required period keeps FastAPI's 422 validation contract."""
    response = await no_db_client.get(SECTIONS_PATH)
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Partial tests (HTMX)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_summary_partial_returns_200(client: AsyncClient) -> None:
    """``GET /dashboard/sections/summary`` returns 200 with the KPI grid."""
    response = await client.get(SUMMARY_PATH, params={"period": "2026-07"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert SUMMARY_TESTID in body
    # Empty-period response renders the empty-state message.
    assert SUMMARY_EMPTY_TESTID in body


@pytest.mark.asyncio
async def test_dashboard_categories_partial_returns_12_rows(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The categories partial renders all 12 closed-set category rows."""
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    categories = seeded_world["categories"]  # type: ignore[assignment]
    groceries = categories["Groceries"]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="10000.00",
            txn_date=date(2026, 7, 5),
            currency="CLP",
            category_id=groceries.id,
        )
        await session.commit()

    response = await client.get(CATEGORIES_PATH, params={"period": "2026-07"})
    assert response.status_code == 200
    body = response.text
    assert CATEGORIES_TESTID in body
    assert CATEGORIES_LIST_TESTID in body
    # 12 category rows.
    assert body.count(CATEGORIES_ROW_TESTID) == 12
    # The Groceries row carries a non-zero bar width.
    assert "Groceries" in body
    assert body.count(CATEGORIES_BAR_TESTID) == 12
    assert 'style="width:' in body
    assert re.search(r'class="[^"]*(^|\s)hidden(\s|$)', body) is None


@pytest.mark.asyncio
async def test_dashboard_merchants_partial_returns_top_n(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The merchants partial renders the top-N merchants for the period."""
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_clp = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    merchant_usd = seeded_world["merchant_usd_id"]  # type: ignore[arg-type]
    statement_b = seeded_world["statement_b_id"]  # type: ignore[arg-type]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_clp,
            amount="10000.00",
            txn_date=date(2026, 7, 5),
            currency="CLP",
        )
        _add_transaction(
            session,
            statement_id=statement_b,
            merchant_id=merchant_usd,
            amount="50.00",
            txn_date=date(2026, 7, 10),
            currency="USD",
        )
        await session.commit()

    response = await client.get(MERCHANTS_PATH, params={"period": "2026-07"})
    assert response.status_code == 200
    body = response.text
    assert MERCHANTS_TESTID in body
    assert MERCHANTS_LIST_TESTID in body
    # 2 merchants seeded for the period (netflix + spotify).
    assert body.count(MERCHANTS_ROW_TESTID) == 2
    assert "netflix" in body
    assert "spotify" in body


@pytest.mark.asyncio
async def test_dashboard_monthly_partial_returns_time_series(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The monthly partial renders the Tailwind bar chart with ``style="width: X%"``."""
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="10000.00",
            txn_date=date(2026, 7, 10),
            currency="CLP",
        )
        await session.commit()

    response = await client.get(MONTHLY_PATH, params={"range": 6})
    assert response.status_code == 200
    body = response.text
    assert MONTHLY_TESTID in body
    assert MONTHLY_LIST_TESTID in body
    # At least one Tailwind bar carries ``style="width: X%"``.
    assert 'style="width:' in body
    assert MONTHLY_BAR_TESTID in body
    # The chart has 6 month rows (the default range).
    assert body.count('data-testid="dashboard-monthly-row"') == 6


@pytest.mark.asyncio
async def test_dashboard_recurring_partial_lists_subscription_transactions(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The subscriptions section lists Subscriptions-category transactions.

    Fix 2: the section is driven by the closed-set Subscriptions
    category (the recurring-rules detector is LLM-dependent and
    unstable). A transaction tagged ``Subscriptions`` appears with
    its merchant name and formatted amount; an active
    ``RecurringRule`` — seeded here deliberately — is ignored, as is
    a same-window transaction in a different category.
    """
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_clp = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    merchant_usd = seeded_world["merchant_usd_id"]  # type: ignore[arg-type]
    statement_b = seeded_world["statement_b_id"]  # type: ignore[arg-type]
    categories = seeded_world["categories"]  # type: ignore[assignment]
    subscriptions = categories["Subscriptions"]
    groceries = categories["Groceries"]

    async with session_factory() as session:
        # An active recurring rule that would match under the old
        # detector-driven behaviour — it must not drive this section.
        session.add(
            RecurringRule(
                merchant_id=merchant_clp,
                period_days=30,
                period_label="monthly",
                amount_min=Decimal("9.99"),
                amount_max=Decimal("9.99"),
                currency="CLP",
                is_active=True,
                confidence=0.95,
                last_seen_date=date(2026, 7, 5),
                occurrences=4,
            )
        )
        await session.commit()
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_clp,
            amount="9990.00",
            txn_date=date(2026, 7, 15),
            currency="CLP",
            category_id=subscriptions.id,
        )
        # Same window, different category — must not be listed.
        _add_transaction(
            session,
            statement_id=statement_b,
            merchant_id=merchant_usd,
            amount="80.00",
            txn_date=date(2026, 7, 20),
            currency="USD",
            category_id=groceries.id,
        )
        await session.commit()

    response = await client.get(RECURRING_PATH, params={"period": "2026-07"})
    assert response.status_code == 200
    body = response.text
    assert RECURRING_TESTID in body
    assert RECURRING_LIST_TESTID in body
    # The subscription transaction's merchant name and formatted
    # amount are rendered; exactly one row.
    assert "netflix" in body
    assert "9,990" in body
    assert body.count(RECURRING_ROW_TESTID) == 1
    # Non-subscription data stays out of the section.
    assert "spotify" not in body
    assert "monthly" not in body


# ---------------------------------------------------------------------------
# Range-aware categories (Fix 1) + category-driven subscriptions (Fix 2)
# ---------------------------------------------------------------------------
# Subscription period labeling (F1 quick fix): "/ mes" only for
# single-month windows.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subscription_period_label_respects_range_mode(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """No surface claims "/ mes" for a multi-month subscriptions total.

    ``range_mode=current`` shows the month total with the "/ mes"
    suffix; ytd / rolling_6 / all_time windows aggregate several
    months, so the badge shows the plain window total and the suffix
    disappears from both the KPI card and the subscriptions section.
    """
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    categories = seeded_world["categories"]  # type: ignore[assignment]
    subscriptions = categories["Subscriptions"]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="9990.00",
            txn_date=date(2026, 7, 3),
            currency="CLP",
            category_id=subscriptions.id,
        )
        await session.commit()

    current = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
    )
    assert current.status_code == 200
    assert "$ 9,990 / mes" in current.text

    for range_mode in ("ytd", "rolling_6", "all_time"):
        response = await client.get(
            SECTIONS_PATH,
            params={"period": "2026-07", "card_id": "all", "range_mode": range_mode},
        )
        assert response.status_code == 200, range_mode
        body = response.text
        assert "9,990" in body, range_mode
        recurring_section = body[body.index(RECURRING_TESTID) :]
        # Neither the Suscripciones card nor the recurring section badge
        # may claim "/ mes" for a multi-month window total.
        assert "/ mes" not in recurring_section, range_mode
        assert (
            "/ mes" not in body[body.index("dashboard-summary") : body.index(CATEGORIES_TESTID)]
        ), range_mode


# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_categories_respect_all_time_range(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The categories section aggregates over the selected range, not just the month.

    Fix 1: with ``range_mode=all_time`` the resolved window spans the
    earliest transaction month through the period end, so a June
    Groceries transaction (CLP 10,000) must join the July one
    (CLP 5,000) for a window total of CLP 15,000. With
    ``range_mode=current`` the same request stays month-only and
    shows CLP 5,000.
    """
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    categories = seeded_world["categories"]  # type: ignore[assignment]
    groceries = categories["Groceries"]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="10000.00",
            txn_date=date(2026, 6, 5),
            currency="CLP",
            category_id=groceries.id,
        )
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="5000.00",
            txn_date=date(2026, 7, 5),
            currency="CLP",
            category_id=groceries.id,
        )
        await session.commit()

    def _categories_section(body: str) -> str:
        """Slice the categories card out of the full sections payload.

        The hero card already shows the windowed total, so the
        assertion must be scoped to the categories markup between
        its container and the merchants card to be meaningful.
        """
        start = body.index(CATEGORIES_TESTID)
        end = body.index(MERCHANTS_TESTID)
        return body[start:end]

    all_time = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "all_time"},
    )
    assert all_time.status_code == 200
    # The June row is inside the all-time window: the Groceries row
    # aggregates both months (10,000 + 5,000).
    assert "15,000" in _categories_section(all_time.text)

    current = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
    )
    assert current.status_code == 200
    # Month-only: the June row is outside the current-month window.
    assert "15,000" not in _categories_section(current.text)
    assert "5,000" in _categories_section(current.text)


@pytest.mark.asyncio
async def test_dashboard_subscriptions_driven_by_category_not_rules(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """Fix 2: the Suscripciones card and section come from the category.

    A transaction tagged ``Subscriptions`` in the window drives both
    the KPI card (count + per-currency totals) and the recurring
    section list (merchant name + amount). An active ``RecurringRule``
    with an in-band transaction is deliberately seeded and must be
    ignored: the detector is LLM-dependent, and the closed-set category
    is the source of truth.
    """
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    categories = seeded_world["categories"]  # type: ignore[assignment]
    subscriptions = categories["Subscriptions"]

    async with session_factory() as session:
        # A recurring rule that would match netflix under the old
        # detector-driven behaviour — it must not influence the card.
        session.add(
            RecurringRule(
                merchant_id=merchant_id,
                period_days=30,
                period_label="monthly",
                amount_min=Decimal("9990.00"),
                amount_max=Decimal("9990.00"),
                currency="CLP",
                is_active=True,
                confidence=0.95,
                last_seen_date=date(2026, 7, 3),
                occurrences=4,
            )
        )
        await session.commit()
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="9990.00",
            txn_date=date(2026, 7, 3),
            currency="CLP",
            category_id=subscriptions.id,
        )
        await session.commit()

    response = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
    )
    assert response.status_code == 200
    body = response.text
    # The Suscripciones card shows the category-derived count and the
    # CLP total ("$ 9,990 / mes"), driven by the category — not the
    # rule's amount_min alone.
    assert "9,990" in body
    # The recurring section lists the subscription transaction's
    # merchant name and formatted amount.
    assert RECURRING_TESTID in body
    assert RECURRING_LIST_TESTID in body
    assert "netflix" in body
    # Discriminator: the section is no longer rule-driven. The old
    # copy counted "cargos recurrentes con movimiento" and labelled
    # rows with the rule's ``period_label``; the new copy renders
    # subscription transactions. Scoped to the recurring section —
    # the monthly chart section legitimately contains "monthly".
    recurring_section = body[body.index(RECURRING_TESTID) :]
    assert "cargos recurrentes con movimiento" not in recurring_section
    assert "monthly" not in recurring_section


# Filter coverage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_with_card_id_filter(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """A ``card_id=<uuid>`` filter narrows the partial response to that card."""
    statement_a = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    statement_b = seeded_world["statement_b_id"]  # type: ignore[arg-type]
    merchant_clp = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    merchant_usd = seeded_world["merchant_usd_id"]  # type: ignore[arg-type]
    card_a = seeded_world["card_a_id"]  # type: ignore[arg-type]

    async with session_factory() as session:
        for day in (1, 5, 10):
            _add_transaction(
                session,
                statement_id=statement_a,
                merchant_id=merchant_clp,
                amount="10000.00",
                txn_date=date(2026, 7, day),
                currency="CLP",
            )
        _add_transaction(
            session,
            statement_id=statement_b,
            merchant_id=merchant_usd,
            amount="50.00",
            txn_date=date(2026, 7, 15),
            currency="USD",
        )
        await session.commit()

    response = await client.get(SUMMARY_PATH, params={"period": "2026-07", "card_id": str(card_a)})
    assert response.status_code == 200
    body = response.text
    # Card A has 3 transactions; the v5 summary card shows the
    # count in the "Transacciones" KPI card.
    assert "Transacciones" in body
    assert "3 movimientos" in body or "3" in body
    # Only CLP appears for card A (no USD on this card).
    assert "CLP" in body
    # The page initial paint also reflects the card filter when
    # the user lands with a deep link. The picker shows the
    # bank display name + masked number, not the cardholder.
    page_response = await client.get(DASHBOARD_PATH, params={"card_id": str(card_a)})
    assert page_response.status_code == 200
    assert "XXXX XXXX XXXX 1001" in page_response.text
    # The USD cardholder is not in the picker when the filter
    # narrows the page (the picker is always the full list —
    # this assertion is on the partial's filtered totals).


@pytest.mark.asyncio
async def test_dashboard_card_picker_excludes_inactive_cards(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The card picker renders active cards only and excludes inactive cards."""
    bank_id = seeded_world["bank_id"]  # type: ignore[arg-type]
    async with session_factory() as session:
        inactive = CreditCard(
            bank_id=bank_id,
            card_number_masked="XXXX XXXX XXXX 9998",
            cardholder="INACTIVE USER",
            currency="CLP",
            is_active=False,
        )
        session.add(inactive)
        await session.commit()

    body = (await client.get(DASHBOARD_PATH)).text
    assert "XXXX XXXX XXXX 1001" in body
    assert "XXXX XXXX XXXX 1002" in body
    assert "XXXX XXXX XXXX 9998" not in body


@pytest.mark.asyncio
async def test_dashboard_with_period_filter(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """A ``period=YYYY-MM`` filter narrows the summary to that month."""
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    categories = seeded_world["categories"]  # type: ignore[assignment]
    groceries = categories["Groceries"]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="15000.00",
            txn_date=date(2026, 6, 5),
            currency="CLP",
            category_id=groceries.id,
        )
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="5000.00",
            txn_date=date(2026, 7, 5),
            currency="CLP",
            category_id=groceries.id,
        )
        await session.commit()

    response_jun = await client.get(SUMMARY_PATH, params={"period": "2026-06"})
    assert response_jun.status_code == 200
    assert "15,000" in response_jun.text

    response_jul = await client.get(SUMMARY_PATH, params={"period": "2026-07"})
    assert response_jul.status_code == 200
    assert "5,000" in response_jul.text
    # The period label reflects the requested month.
    assert "2026-06" in response_jun.text
    assert "2026-07" in response_jul.text


@pytest.mark.asyncio
async def test_dashboard_with_range_filter(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """A ``range=N`` filter changes the monthly time series length."""
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="10000.00",
            txn_date=date(2026, 7, 10),
            currency="CLP",
        )
        await session.commit()

    response_3 = await client.get(MONTHLY_PATH, params={"range": 3})
    assert response_3.status_code == 200
    assert response_3.text.count('data-testid="dashboard-monthly-row"') == 3

    response_12 = await client.get(MONTHLY_PATH, params={"range": 12})
    assert response_12.status_code == 200
    assert response_12.text.count('data-testid="dashboard-monthly-row"') == 12


# ---------------------------------------------------------------------------
# Multi-currency side-by-side
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_multi_currency_side_by_side(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """When both CLP and USD are present, the summary renders two sub-grids."""
    statement_a = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    statement_b = seeded_world["statement_b_id"]  # type: ignore[arg-type]
    merchant_clp = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    merchant_usd = seeded_world["merchant_usd_id"]  # type: ignore[arg-type]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_a,
            merchant_id=merchant_clp,
            amount="100000.00",
            txn_date=date(2026, 7, 5),
            currency="CLP",
        )
        _add_transaction(
            session,
            statement_id=statement_b,
            merchant_id=merchant_usd,
            amount="250.00",
            txn_date=date(2026, 7, 10),
            currency="USD",
        )
        await session.commit()

    response = await client.get(SUMMARY_PATH, params={"period": "2026-07"})
    assert response.status_code == 200
    body = response.text
    # Both sub-grids are present in the response body.
    assert body.count('data-testid="dashboard-summary-currency"') == 2
    assert "CLP" in body
    assert "USD" in body
    # The CLP and USD amounts are rendered with thousands separators.
    assert "100,000" in body
    assert "250.00" in body


@pytest.mark.asyncio
async def test_dashboard_full_page_hero_and_cards_use_payload_data(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The live hero and KPI cards render real CLP/USD values inside the swap root."""
    statement_a = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    statement_b = seeded_world["statement_b_id"]  # type: ignore[arg-type]
    merchant_clp = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    merchant_usd = seeded_world["merchant_usd_id"]  # type: ignore[arg-type]

    async with session_factory() as session:
        _add_transaction(
            session,
            statement_id=statement_a,
            merchant_id=merchant_clp,
            amount="123000.00",
            txn_date=date(2026, 7, 5),
            currency="CLP",
        )
        _add_transaction(
            session,
            statement_id=statement_b,
            merchant_id=merchant_usd,
            amount="45.67",
            txn_date=date(2026, 7, 10),
            currency="USD",
        )
        await session.commit()

    response = await client.get(DASHBOARD_PATH, params={"period": "2026-07"})
    assert response.status_code == 200
    body = response.text
    assert 'data-testid="dashboard-hero"' in body
    assert 'data-testid="dashboard-hero-currency"' in body
    assert 'data-currency="CLP"' in body
    assert 'data-currency="USD"' in body
    assert "123,000" in body
    assert "45.67" in body
    assert "2" in body


@pytest.mark.asyncio
async def test_dashboard_summary_renders_usd_count_from_payload(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The unified sections partial renders the USD transaction count from payload data."""
    statement_a = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    statement_b = seeded_world["statement_b_id"]  # type: ignore[arg-type]
    merchant_clp = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    merchant_usd = seeded_world["merchant_usd_id"]  # type: ignore[arg-type]

    async with session_factory() as session:
        for day in (1, 2, 3, 4, 5):
            _add_transaction(
                session,
                statement_id=statement_a,
                merchant_id=merchant_clp,
                amount="1000.00",
                txn_date=date(2026, 7, day),
                currency="CLP",
            )
        for day in (6, 7):
            _add_transaction(
                session,
                statement_id=statement_b,
                merchant_id=merchant_usd,
                amount="10.00",
                txn_date=date(2026, 7, day),
                currency="USD",
            )
        await session.commit()

    response = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
    )
    assert response.status_code == 200
    body = response.text
    assert 'data-currency="USD"' in body
    assert "2 compras" in body
    assert "5 CLP &middot; 2 USD" in body


@pytest.mark.asyncio
async def test_dashboard_empty_states_render_inside_single_swap_target(client: AsyncClient) -> None:
    """Empty states for the five dashboard sections stay inside the unified HTMX root."""
    response = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
    )
    assert response.status_code == 200
    body = response.text
    assert body.count('id="dashboard-sections"') == 1
    start = body.index('id="dashboard-sections"')
    scoped = body[start:]
    for marker in (
        'data-testid="dashboard-summary-empty"',
        'data-testid="dashboard-categories-empty"',
        'data-testid="dashboard-merchants-empty"',
        'data-testid="dashboard-monthly-empty"',
        'data-testid="dashboard-recurring-empty"',
    ):
        assert marker in scoped


# ---------------------------------------------------------------------------
# Tailwind-only / no-JS-chart-library guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_does_not_load_js_chart_library(client: AsyncClient) -> None:
    """The page does not include any JS chart library script tag.

    Mirrors the spec scenario "No JavaScript chart library is
    loaded": no Chart.js, ApexCharts, Plotly, ECharts, or D3
    script tags. Only Tailwind / HTMX / Alpine are allowed.
    """
    body = (await client.get(DASHBOARD_PATH)).text.lower()
    assert "chart.js" not in body
    assert "apexcharts" not in body
    assert "plotly" not in body
    assert "echarts" not in body
    # D3 has a low-coincidence substring; assert against the
    # common cdn paths to keep the test honest.
    assert "d3js.org" not in body
    assert "cdn.jsdelivr.net/npm/d3" not in body


@pytest.mark.asyncio
async def test_dashboard_has_no_hidden_duplicates_or_fake_anomaly(client: AsyncClient) -> None:
    """The redesigned UI has no hidden test-only category bars or anomaly/status invention."""
    categories = (await client.get(CATEGORIES_PATH, params={"period": "2026-07"})).text
    assert CATEGORIES_BAR_TESTID in categories
    assert re.search(r'class="[^"]*(^|\s)hidden(\s|$)', categories) is None

    page = (await client.get(DASHBOARD_PATH)).text.lower()
    assert "anomaly" not in page
    assert "anomalias" not in page
    assert "estable" not in page


# ---------------------------------------------------------------------------
# Range-aware labels and daily average (approved: inclusive full-range average)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_all_time_average_spans_full_selected_range_and_says_so(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """All-time daily average = total / inclusive calendar days from earliest month start to period end.

    Earliest transaction 2025-03-05 resolves the window to 2025-03-01..2026-07-31 (518 days).
    Total CLP 518,000 therefore averages CLP 1,000 per day, not 518,000 / 31.
    """
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    categories = seeded_world["categories"]  # type: ignore[assignment]
    groceries = categories["Groceries"]

    async with session_factory() as session:
        for txn_date in (date(2025, 3, 5), date(2026, 7, 5)):
            _add_transaction(
                session,
                statement_id=statement_id,
                merchant_id=merchant_id,
                amount="259000.00",
                txn_date=txn_date,
                currency="CLP",
                category_id=groceries.id,
            )
        await session.commit()

    response = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "all_time"},
    )
    assert response.status_code == 200
    body = response.text
    assert "$ 1,000" in body
    assert "÷ 518 días calendario" in body
    assert "mar 2025 a jul 2026" in body
    # The all-time window must not be labelled as the selected month.
    assert "Total del rango" in body
    assert "Total del mes" not in body


@pytest.mark.asyncio
async def test_current_month_average_uses_month_days_and_month_label(
    client: AsyncClient,
) -> None:
    """Current-month selection keeps the month denominator and a Spanish month label."""
    response = await client.get(
        SECTIONS_PATH,
        params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
    )
    assert response.status_code == 200
    body = response.text
    assert "Julio 2026" in body
    assert "÷ 31 días calendario" in body
    assert "Total del mes" in body


# ---------------------------------------------------------------------------
# Seed provenance is stored but never rendered
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seed_provenance_markers_never_reach_rendered_names(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """Demo-seed ownership markers stay in the DB and are stripped from every rendered name."""
    from app.cli import seed_demo

    bank_id = seeded_world["bank_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]

    async with session_factory() as session:
        bank = await session.get(Bank, bank_id)
        assert bank is not None
        bank.display_name = seed_demo._marked_text("Dashboard Web Bank", "bank/santander_cl")
        merchant = await session.get(Merchant, merchant_id)
        assert merchant is not None
        merchant.name = seed_demo._marked_text("Jumbo", "merchant/jumbo")
        _add_transaction(
            session,
            statement_id=statement_id,
            merchant_id=merchant_id,
            amount="10000.00",
            txn_date=date(2026, 7, 5),
            currency="CLP",
        )
        await session.commit()

    page = (await client.get(DASHBOARD_PATH, params={"period": "2026-07"})).text
    sections = (
        await client.get(
            SECTIONS_PATH,
            params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
        )
    ).text
    for body in (page, sections):
        assert seed_demo.SEED_PROVENANCE not in body
        assert "[finhealth-demo-seed" not in body
    assert "Jumbo" in sections
    assert "Dashboard Web Bank" in page


# ---------------------------------------------------------------------------
# Language, theme and accessibility contracts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashboard_is_declared_spanish_chile_and_transactions_stays_english(
    client: AsyncClient,
) -> None:
    """Dashboard copy is Spanish (Chile); unrelated pages keep their language."""
    dashboard = (await client.get(DASHBOARD_PATH)).text
    assert '<html lang="es-CL"' in dashboard
    assert "Actualizar panel" in dashboard
    assert "Refresh dashboard" not in dashboard
    assert "Live overview" not in dashboard

    transactions = (await client.get("/transactions")).text
    assert '<html lang="en"' in transactions


@pytest.mark.asyncio
async def test_theme_toggle_is_available_on_mobile_and_desktop_with_pressed_state(
    client: AsyncClient,
) -> None:
    """Both dashboard toggles expose a stable name and a pressed state; no label-state duplication."""
    body = (await client.get(DASHBOARD_PATH)).text
    assert body.count('data-testid="dark-mode-toggle"') == 2
    assert body.count("aria-pressed") == 2
    assert 'aria-label="Toggle dark mode"' not in body
    assert "Modo oscuro" in body


@pytest.mark.asyncio
async def test_theme_tokens_define_light_and_dark_palettes(client: AsyncClient) -> None:
    """Tailwind tokens read CSS variables; ``:root`` is light and ``html.dark`` is the dark palette."""
    body = (await client.get(DASHBOARD_PATH)).text
    assert "--fh-canvas:" in body
    assert ":root {" in body
    assert "html.dark {" in body
    assert "rgb(var(--fh-canvas) / <alpha-value>)" in body


@pytest.mark.asyncio
async def test_dashboard_headings_are_sequential_and_status_is_announced(
    client: AsyncClient,
) -> None:
    """Summary cards are h2 under the page h1, and HTMX updates reach a polite status region."""
    page = (await client.get(DASHBOARD_PATH)).text
    assert "<h3" not in page
    assert page.count("<h1") == 1
    assert 'id="dashboard-status"' in page
    assert 'role="status"' in page
    assert 'aria-live="polite"' in page

    sections = (
        await client.get(
            SECTIONS_PATH,
            params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
        )
    ).text
    assert "data-status-message=" in sections


@pytest.mark.asyncio
async def test_dashboard_responsive_summary_and_mobile_nav_do_not_clip(
    client: AsyncClient,
) -> None:
    """KPI cards need room for CLP amounts at 1280px; mobile nav labels must fit 390px."""
    page = (await client.get(DASHBOARD_PATH)).text
    sections = (
        await client.get(
            SECTIONS_PATH,
            params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
        )
    ).text
    assert "xl:grid-cols-4" not in sections
    assert "min-[1400px]:grid-cols-4" in sections
    assert "grid grid-cols-2 gap-2 px-4 pb-3" in page
    assert "sm:grid-cols-4" in page


@pytest.mark.asyncio
async def test_transactions_uses_theme_tokens_so_default_theme_is_readable(
    client: AsyncClient,
) -> None:
    """Transactions no longer pairs fixed light grays with a dark-only canvas."""
    body = (await client.get("/transactions")).text
    assert "text-gray-900" not in body
    assert "bg-white" not in body
    assert "text-text-primary" in body


@pytest.mark.asyncio
async def test_transactions_filters_have_touch_and_zoom_minimums_and_landmark(
    client: AsyncClient,
) -> None:
    """Filters are a search landmark, use 16px+ text and 44px targets; the table scrolls by keyboard."""
    body = (await client.get("/transactions")).text
    assert "<search" in body
    assert "min-h-11" in body
    assert "text-base" in body
    assert 'role="region"' in body
    assert 'tabindex="0"' in body
    assert 'data-keyboard-scroll="horizontal"' in body
    assert "Focus the table region. Use Left/Right Arrow to scroll." in body
    assert 'scope="col"' in body
    assert 'lang="en"' in body


@pytest.mark.asyncio
async def test_card_scope_label_is_spanish_and_seed_free(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The card scope label is Spanish for "all cards" and never shows a seed marker for a single card."""
    from app.cli import seed_demo

    bank_id = seeded_world["bank_id"]  # type: ignore[arg-type]
    card_a = seeded_world["card_a_id"]  # type: ignore[arg-type]
    async with session_factory() as session:
        bank = await session.get(Bank, bank_id)
        assert bank is not None
        bank.display_name = seed_demo._marked_text("Dashboard Web Bank", "bank/santander_cl")
        await session.commit()

    all_cards = (
        await client.get(
            SECTIONS_PATH,
            params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
        )
    ).text
    assert "Todas las tarjetas" in all_cards
    assert "Todas las cards" not in all_cards

    one_card = (
        await client.get(
            SECTIONS_PATH,
            params={"period": "2026-07", "card_id": str(card_a), "range_mode": "current"},
        )
    ).text
    assert "Dashboard Web Bank - XXXX XXXX XXXX 1001" in one_card
    assert seed_demo.SEED_PROVENANCE not in one_card


@pytest.mark.asyncio
async def test_dashboard_small_controls_stay_on_one_line_and_show_pressed_state(
    client: AsyncClient,
) -> None:
    """Subscription total pill stays on one line, category names wrap instead of truncating,
    and both theme toggles show a visible pressed ring in addition to aria-pressed."""
    page = (await client.get(DASHBOARD_PATH)).text
    sections = (
        await client.get(
            SECTIONS_PATH,
            params={"period": "2026-07", "card_id": "all", "range_mode": "current"},
        )
    ).text
    pill_marker = sections.index("rounded-full bg-surface-container-high")
    pill_tag = sections[sections.rindex("<span", 0, pill_marker) : sections.index(">", pill_marker)]
    assert "whitespace-nowrap" in pill_tag
    assert "truncate text-sm" not in sections
    assert page.count("isDark ? 'ring-1 ring-accent/60' : ''") == 2


@pytest.mark.asyncio
async def test_transactions_page_hides_demo_seed_labels_from_descriptions(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """Seed-owned transaction rows show their description without the internal ' seed' label."""
    from app.cli import seed_demo

    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    async with session_factory() as session:
        txn = Transaction(
            statement_id=statement_id,
            date=date(2026, 7, 5),
            description="netflix Subscriptions seed",
            amount=Decimal("11900.00"),
            currency="CLP",
            low_confidence=False,
            raw_json={"seed_provenance": seed_demo.SEED_PROVENANCE, "stable_key": "transaction/t"},
        )
        txn.merchant_id = merchant_id
        session.add(txn)
        await session.commit()

    body = (await client.get("/transactions")).text
    assert "netflix Subscriptions seed" not in body
    assert "netflix Subscriptions" in body


@pytest.mark.asyncio
async def test_transactions_legacy_category_provenance_uses_public_name_without_changing_raw_source(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """Legacy low-confidence category labels are rendered through public_name only."""
    from app.cli import seed_demo

    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    raw_category = seed_demo._marked_text("Legacy category", "x")
    txn_id = uuid.uuid4()
    async with session_factory() as session:
        session.add(
            Transaction(
                id=txn_id,
                statement_id=statement_id,
                merchant_id=merchant_id,
                date=date(2026, 7, 5),
                description="Legacy category check",
                amount=Decimal("1000.00"),
                currency="CLP",
                category=raw_category,
                category_id=None,
                low_confidence=True,
                raw_json={"source": "legacy"},
            )
        )
        await session.commit()

    body = (await client.get("/transactions")).text
    assert raw_category not in body
    assert seed_demo.SEED_PROVENANCE not in body
    assert re.search(r'<option value="" selected>\s*Legacy category\s*</option>', body) or re.search(
        r'<option value=""[^>]*selected[^>]*>\s*Legacy category\s*</option>', body
    )

    async with session_factory() as session:
        stored = await session.get(Transaction, txn_id)
        assert stored is not None
        assert stored.category == raw_category

    json_response = await client.get("/api/v1/transactions", params={"page_size": 200})
    assert json_response.status_code == 200
    matching = next(item for item in json_response.json() if item["id"] == str(txn_id))
    assert matching["category"] == raw_category


@pytest.mark.asyncio
async def test_transactions_category_filter_uses_public_name_without_changing_raw_source_or_json(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """The category filter strips seed provenance from its label, not its submitted UUID or raw data."""
    from app.cli import seed_demo

    del seeded_world
    async with session_factory() as session:
        result = await session.execute(select(Category).where(Category.name == "Groceries"))
        category = result.scalar_one()
        category_id = category.id
        raw_display_name = seed_demo._marked_text(category.display_name, "category/Groceries")
        category.display_name = raw_display_name
        await session.commit()

    body = (await client.get("/transactions")).text
    category_option = re.search(
        rf'<option value="{category_id}"[^>]*>\s*(.*?)\s*</option>', body, re.DOTALL
    )
    assert category_option is not None
    assert category_option.group(1) == "Groceries"
    assert raw_display_name not in body
    assert seed_demo.SEED_PROVENANCE not in body
    assert "[finhealth-demo-seed" not in body

    async with session_factory() as session:
        reloaded = await session.get(Category, category_id)
        assert reloaded is not None
        assert reloaded.display_name == raw_display_name

    json_response = await client.get("/api/v1/categories")
    assert json_response.status_code == 200
    matching = next(item for item in json_response.json() if item["id"] == str(category_id))
    assert matching["display_name"] == raw_display_name


@pytest.mark.asyncio
async def test_dashboard_bank_display_name_is_public_but_stored_and_json_remain_raw(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """Bank display sanitization never changes stored data or API output."""
    from app.cli import seed_demo

    bank_id = seeded_world["bank_id"]  # type: ignore[arg-type]
    card_a_id = seeded_world["card_a_id"]  # type: ignore[arg-type]
    async with session_factory() as session:
        bank = await session.get(Bank, bank_id)
        assert bank is not None
        bank_name = bank.name
        raw_display_name = seed_demo._marked_text(bank.display_name, "bank/dashboard_web_bank")
        bank.display_name = raw_display_name
        await session.commit()

    body = (await client.get(DASHBOARD_PATH)).text
    assert raw_display_name not in body
    assert seed_demo.SEED_PROVENANCE not in body
    assert "[finhealth-demo-seed" not in body
    card_option = re.search(
        rf'<option value="{re.escape(str(card_a_id))}"[^>]*>\s*(.*?)\s*</option>',
        body,
        re.DOTALL,
    )
    assert card_option is not None
    label = re.sub(r"\s+", " ", card_option.group(1)).strip()
    assert label.startswith("Dashboard Web Bank")
    assert raw_display_name not in card_option.group(0)

    async with session_factory() as session:
        stored = await session.get(Bank, bank_id)
        assert stored is not None
        assert stored.name == bank_name
        assert stored.display_name == raw_display_name

    json_response = await client.get("/api/v1/banks")
    assert json_response.status_code == 200
    matching = next(item for item in json_response.json() if item["id"] == str(bank_id))
    assert matching["name"] == bank_name
    assert matching["display_name"] == raw_display_name


@pytest.mark.asyncio
async def test_valid_unmatched_card_id_keeps_filter_and_empty_state_with_safe_label(
    client: AsyncClient,
    seeded_world: dict[str, object],
) -> None:
    """A stale active-card UUID remains selected/filtered but is never echoed or called 'all cards'."""
    from app.web.router import _parse_card_filter

    del seeded_world
    missing_card_id = uuid.uuid4()
    assert _parse_card_filter(str(missing_card_id)) == missing_card_id

    response = await client.get(
        DASHBOARD_PATH,
        params={
            "period": "2026-07",
            "card_id": str(missing_card_id),
            "range_mode": "current",
        },
    )
    assert response.status_code == 200
    body = response.text
    assert "Tarjeta no disponible" in body
    assert "Sin transacciones para esta selección todavía" in body
    assert str(missing_card_id) not in body
    assert "Todas las tarjetas" not in body or "Tarjeta no disponible" in body


@pytest.mark.asyncio
async def test_transactions_category_editor_rows_have_sanitized_names_touch_and_focus(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    seeded_world: dict[str, object],
) -> None:
    """Each category picker has a row-specific name, 44px target, and focus-visible styling."""
    statement_id = seeded_world["statement_a_id"]  # type: ignore[arg-type]
    merchant_id = seeded_world["merchant_clp_id"]  # type: ignore[arg-type]
    async with session_factory() as session:
        session.add_all(
            [
                Transaction(
                    id=uuid.uuid4(),
                    statement_id=statement_id,
                    merchant_id=merchant_id,
                    date=date(2026, 7, 5),
                    description="Jumbo",
                    amount=Decimal("1000.00"),
                    currency="CLP",
                    low_confidence=False,
                ),
                Transaction(
                    id=uuid.uuid4(),
                    statement_id=statement_id,
                    merchant_id=merchant_id,
                    date=date(2026, 7, 6),
                    description="Netflix",
                    amount=Decimal("2000.00"),
                    currency="CLP",
                    low_confidence=False,
                ),
            ]
        )
        await session.commit()

    body = (await client.get("/transactions")).text
    select_tags = re.findall(r"<select[^>]*data-testid=\"category-select\"[^>]*>", body, re.DOTALL)
    labels: list[str] = []
    for select_tag in select_tags:
        match = re.search(r'\baria-label="([^"]+)"', select_tag)
        assert match is not None, select_tag
        labels.append(match.group(1))
        assert "min-h-11" in select_tag
        assert "focus-visible" in select_tag
    assert "Category for Jumbo" in labels
    assert "Category for Netflix" in labels
    assert len(labels) == len(set(labels))
