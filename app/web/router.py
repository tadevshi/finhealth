"""Web (HTML) routes.

Server-rendered pages using Jinja2 templates. The base template
(``app/web/templates/base.html``) wires the full frontend stack
(HTMX, Alpine.js, Tailwind CSS) and the dark-mode toggle, so a
single ``index`` handler is enough for the Phase 0 MVP.

The router is mounted at the application root (no prefix) by
:mod:`app.main`. ``GET /`` redirects to ``/dashboard``; the API
surface lives under ``/api/v1`` and is wired separately by
:mod:`app.api.v1.router`.
"""

from __future__ import annotations

import calendar
import uuid
from datetime import date as date_typ
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.models.bank import Bank
from app.models.category import Category
from app.models.credit_card import CreditCard
from app.models.statement import Statement
from app.models.transaction import Transaction
from app.schemas.domain import CardRegistration
from app.services.cards import BankNotFoundError, list_cards, register_cards
from app.services.dashboard import DashboardService
from app.services.dashboard_selection import (
    DashboardSelection,
    RangeMode,
    YearMonth,
    format_window_label,
    inclusive_day_count,
    parse_selection,
    range_mode_options,
    resolve_window,
)
from app.web.display import install_public_filters, strip_seed_provenance

# Templates directory resolved relative to this file so the router
# works regardless of the working directory the app is launched from
# (uvicorn, pytest, Docker, ...). The same pattern is used by
# ``app.main`` for the static files mount.
TEMPLATES_DIR: Path = Path(__file__).parent / "templates"
templates: Jinja2Templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
# Names and descriptions are rendered without internal demo-seed markers.
install_public_filters(templates.env.filters)

web_router: APIRouter = APIRouter(tags=["web"])


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def parse_optional_date(raw: str | None, *, field: str) -> date_typ | None:
    """Parse a query-string date, treating an empty value as "no filter".

    The HTML filter form serialises untouched fields as empty
    strings (``date_from=&date_to=&min_amount=``), and programmatic
    clients can send the same shape. An empty or whitespace-only
    value therefore means "absent" and yields ``None``.

    A non-empty unparseable value keeps the strict 422 contract —
    "treat empty as absent" must never become "ignore invalid". The
    error detail names the offending ``field`` so the client can
    locate the bad value.

    The JSON API at ``app.api.v1.transactions`` imports these helpers
    so the HTML and JSON surfaces share one parsing rule.
    """
    if raw is None or raw.strip() == "":
        return None
    try:
        return date_typ.fromisoformat(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"`{field}` must be an ISO date (YYYY-MM-DD); got {raw!r}",
        ) from exc


def parse_optional_decimal(raw: str | None, *, field: str) -> Decimal | None:
    """Parse a query-string decimal, treating an empty value as "no filter".

    Mirrors :func:`parse_optional_date`: empty/whitespace-only values
    are absent, garbage non-empty values raise HTTP 422 with a clear
    detail naming the offending ``field``, and valid non-empty values
    keep their exact behaviour.
    """
    if raw is None or raw.strip() == "":
        return None
    try:
        value = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise HTTPException(
            status_code=422,
            detail=f"`{field}` must be a decimal number; got {raw!r}",
        ) from exc
    if not value.is_finite():
        # Decimal accepts NaN/sNaN/Infinity without raising; those values
        # are meaningless as amount bounds and previously Pydantic's
        # Decimal query parsing rejected them, so keep the 422 contract.
        raise HTTPException(
            status_code=422,
            detail=f"`{field}` must be a finite decimal number; got {raw!r}",
        )
    return value


async def _query_transactions(
    session: AsyncSession,
    *,
    statement_id: uuid.UUID | None,
    date_from: date_typ | None,
    date_to: date_typ | None,
    min_amount: Decimal | None,
    max_amount: Decimal | None,
    description: str | None,
    currency: str | None,
    category_id: list[uuid.UUID] | None = None,
    uncategorized: bool = False,
) -> list[Transaction]:
    """Build and execute the transactions list query for the web layer.

    Centralised so :func:`transactions_page` and
    :func:`transactions_rows_partial` produce identical results for
    the same filter set — a refresh of the full page and an HTMX
    partial request are guaranteed to agree. The Query
    declarations stay on the route functions (FastAPI needs them
    there to validate the wire format); the body of the query
    lives here.

    The function takes a session as its first positional argument
    so the route handlers can stay trivial::

        transactions = await _query_transactions(
            session, statement_id=..., date_from=..., ...
        )

    The session is a plain :class:`AsyncSession` (not a FastAPI
    ``Depends``) because the helper is called directly by the
    route functions, not by FastAPI's dependency injector. The
    route-level ``Depends(get_session)`` provides the session to
    the caller; the helper just receives whatever the caller
    hands it.

    Parameters mirror the route-level Query params one-to-one.
    ``category_id`` and ``uncategorized`` were added in
    Phase 2 PR #3 (Categories UI) and ride the same SQL
    builder; both compose as a parenthesized ``or_`` so the
    precedence is correct when combined with the AND
    filters above (see ``app/api/v1/transactions.py`` for the
    parallel implementation on the JSON API).

    Filters compose with ``AND``. A filter that is ``None`` is
    not applied. ``description`` uses SQL ``ILIKE`` so the match
    is case-insensitive — the only sensible default for a
    free-text search box.
    """
    query = select(Transaction)
    if statement_id is not None:
        query = query.where(Transaction.statement_id == statement_id)
    if date_from is not None:
        query = query.where(Transaction.date >= date_from)
    if date_to is not None:
        query = query.where(Transaction.date <= date_to)
    if min_amount is not None:
        # ``amount`` is signed; bounding the *absolute* value
        # means a refund of $1.000 and a charge of $1.000 both
        # match ``min_amount=500``. ``InstrumentedAttribute``
        # does not expose ``.abs()`` directly, so we use SQL's
        # ``func.abs`` and compare in SQL rather than Python.
        query = query.where(func.abs(Transaction.amount) >= min_amount)
    if max_amount is not None:
        query = query.where(func.abs(Transaction.amount) <= max_amount)
    if description is not None:
        # ``ilike`` provides case-insensitive PostgreSQL matching.
        # is already case-insensitive for ASCII. We use
        # ``func.lower`` on both sides so the SQL is portable.
        needle = f"%{description.lower()}%"
        query = query.where(func.lower(Transaction.description).like(needle))
    # The form's "All" option serialises as ``currency=``; FastAPI binds
    # that empty value as an empty string, which means "no currency filter".
    if currency == "":
        currency = None
    if currency is not None:
        query = query.where(Transaction.currency == currency)

    # Category filters — the closed-set ``category_id`` UUID and
    # the "untagged" sentinel compose as a parenthesized ``OR``:
    #
    # * both supplied  -> ``category_id IN (...) OR (IS NULL OR low_confidence=True)``
    # * only UUIDs     -> ``category_id IN (...)``
    # * only untagged  -> ``(category_id IS NULL OR low_confidence=True)``
    # * neither        -> no WHERE clause
    from sqlalchemy import or_  # local import keeps the helper

    # import cluster small for the common no-filter case.
    from sqlalchemy.sql.elements import ColumnElement

    if category_id or uncategorized:
        # ``ColumnElement`` is the common supertype so the
        # ``.in_(...)`` and ``.is_(...)`` calls (which return
        # different SQL element types) compose into one
        # list. ``BinaryExpression`` in the type stub is too
        # narrow for the union.
        clauses: list[ColumnElement[bool]] = []
        if category_id:
            clauses.append(Transaction.category_id.in_(category_id))
        if uncategorized:
            clauses.append(
                or_(
                    Transaction.category_id.is_(None),
                    Transaction.low_confidence.is_(True),
                )
            )
        query = query.where(or_(*clauses))

    # Stable order: oldest transaction first, with a
    # tiebreaker on the primary key so two rows with the same
    # date do not shift between pages.
    query = query.order_by(Transaction.date.asc(), Transaction.id.asc())

    result = await session.execute(query)
    return list(result.scalars().all())


async def _list_categories(session: AsyncSession) -> list[Category]:
    """Return every :class:`Category` row ordered by ``sort_order`` ascending.

    Centralised so the partial template and the filter form
    see the same ordering. Mirrors the JSON endpoint at
    ``GET /api/v1/categories``; the response shape is the
    same (sorted by ``sort_order``).
    """
    result = await session.execute(select(Category).order_by(Category.sort_order.asc()))
    return list(result.scalars().all())


async def _list_active_banks(session: AsyncSession) -> list[Bank]:
    """Return active banks ordered by display name for the card form."""
    result = await session.execute(
        select(Bank).where(Bank.is_active.is_(True)).order_by(Bank.display_name.asc())
    )
    return list(result.scalars().all())


def _friendly_card_errors(exc: ValidationError) -> list[str]:
    """Translate card-registration validation errors into friendly copy."""
    messages: list[str] = []

    def add(message: str) -> None:
        if message not in messages:
            messages.append(message)

    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        if "bank_id" in location:
            add("Selecciona un banco activo.")
        elif "cardholder" in location:
            add("Ingresa el nombre del titular.")
        elif "last_four" in location:
            add("Ingresa los últimos 4 dígitos de la tarjeta (solo números).")
        elif "currencies" in location:
            if "include CLP, USD" in str(error.get("msg", "")):
                add("Selecciona al menos una moneda (CLP o USD).")
            else:
                add(
                    "Revisa las monedas y cupos: CLP debe ser un monto entero y "
                    "USD hasta 2 decimales, ambos no negativos."
                )
        else:
            add("Revisa los datos de la tarjeta e inténtalo de nuevo.")
    return messages or ["Revisa los datos de la tarjeta e inténtalo de nuevo."]


async def _render_cards_page(
    request: Request,
    session: AsyncSession,
    *,
    form: dict[str, Any] | None = None,
    errors: list[str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Render the card-registration page, loading banks and registered cards."""
    context: dict[str, Any] = {
        "app_name": request.app.state.settings.APP_NAME,
        "banks": await _list_active_banks(session),
        "cards": await list_cards(session),
        "form": form
        if form is not None
        else {
            "bank_id": "",
            "cardholder": "",
            "last_four": "",
            "currencies": {"CLP": False, "USD": False},
            "limit_CLP": "",
            "limit_USD": "",
        },
        "errors": errors or [],
    }
    return templates.TemplateResponse(
        request=request,
        name="cards.html",
        context=context,
        status_code=status_code,
    )


# ---------------------------------------------------------------------------
# Page routes
# ---------------------------------------------------------------------------


@web_router.get(
    "/",
    response_class=RedirectResponse,
    summary="Root — redirect to the dashboard",
    status_code=307,
)
async def index() -> RedirectResponse:
    """Redirect ``/`` to ``/dashboard``.

    The dashboard is the natural entry point and the upload page
    has been retired in favour of API-only JSON ingestion. Using a
    307 (rather than 302) preserves the HTTP method, which
    matters if a future endpoint accepts POST at the root.
    """
    return RedirectResponse(url="/dashboard", status_code=307)


@web_router.get(
    "/transactions",
    response_class=HTMLResponse,
    summary="Filterable, paginated transaction list page",
    responses={
        200: {
            "description": "Server-rendered transactions page with the filter "
            "form and the (possibly empty) table.",
            "content": {"text/html": {}},
        },
    },
)
async def transactions_page(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    statement_id: Annotated[
        uuid.UUID | None,
        Query(description="Optional filter to a single statement."),
    ] = None,
    date_from: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive lower bound on the posting date (ISO YYYY-MM-DD). "
                "An empty string means no filter."
            ),
        ),
    ] = None,
    date_to: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive upper bound on the posting date (ISO YYYY-MM-DD). "
                "An empty string means no filter."
            ),
        ),
    ] = None,
    min_amount: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive lower bound on the absolute amount. An empty string means no filter."
            ),
        ),
    ] = None,
    max_amount: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive upper bound on the absolute amount. An empty string means no filter."
            ),
        ),
    ] = None,
    description: Annotated[
        str | None,
        Query(description="Case-insensitive substring match on the description."),
    ] = None,
    currency: Annotated[
        str | None,
        Query(description="ISO-4217 code ('CLP' or 'USD')."),
    ] = None,
    category_id: Annotated[
        list[uuid.UUID] | None,
        Query(
            description=(
                "Repeatable filter — limit the page to transactions whose "
                "category_id matches any of the supplied UUIDs. Combine with "
                "`uncategorized=true` to also include untagged rows."
            ),
        ),
    ] = None,
    uncategorized: Annotated[
        bool,
        Query(
            description=(
                "When true, also include transactions whose category_id is "
                "NULL or whose low_confidence flag is true."
            ),
        ),
    ] = False,
) -> HTMLResponse:
    """Render the transactions page with the first page of rows.

    The page does *not* paginate yet — Phase 1 is small enough
    that a single page of up to ``MAX_PAGE_SIZE`` rows is fine.
    A future WU will add cursor pagination and a footer.

    The query is delegated to :func:`_query_transactions` so
    the full page and the HTMX partial see the same rows for
    the same filter set. The Query declarations stay on the
    route (FastAPI needs them there to validate the wire
    format); the body of the query lives in the helper.

    The category list is loaded via :func:`_list_categories`
    so the per-row ``<select>`` and the filter form's
    multi-select see the same 12 options in the same order.
    """
    # Fix 3: the form serialises untouched fields as empty strings; the
    # empty values mean "no filter" while garbage stays a 422.
    parsed_date_from = parse_optional_date(date_from, field="date_from")
    parsed_date_to = parse_optional_date(date_to, field="date_to")
    parsed_min_amount = parse_optional_decimal(min_amount, field="min_amount")
    parsed_max_amount = parse_optional_decimal(max_amount, field="max_amount")
    transactions = await _query_transactions(
        session,
        statement_id=statement_id,
        date_from=parsed_date_from,
        date_to=parsed_date_to,
        min_amount=parsed_min_amount,
        max_amount=parsed_max_amount,
        description=description,
        currency=currency,
        category_id=category_id,
        uncategorized=uncategorized,
    )
    categories = await _list_categories(session)

    app_name: str = request.app.state.settings.APP_NAME
    context: dict[str, Any] = {
        "app_name": app_name,
        "transactions": transactions,
        "categories": categories,
        "total": len(transactions),
        "filters": {
            "statement_id": statement_id,
            "date_from": parsed_date_from,
            "date_to": parsed_date_to,
            "min_amount": parsed_min_amount,
            "max_amount": parsed_max_amount,
            "description": description,
            "currency": currency,
            "category_id": category_id or [],
            "uncategorized": uncategorized,
        },
    }
    return templates.TemplateResponse(
        request=request,
        name="transactions.html",
        context=context,
    )


@web_router.get(
    "/transactions/rows",
    response_class=HTMLResponse,
    summary="HTMX partial: just the table body rows",
    responses={
        200: {
            "description": "Rendered ``<tr>`` rows for the current filter set. "
            "Intended as the ``hx-target`` of the filter form.",
            "content": {"text/html": {}},
        },
    },
)
async def transactions_rows_partial(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    statement_id: Annotated[
        uuid.UUID | None,
        Query(description="Optional filter to a single statement."),
    ] = None,
    date_from: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive lower bound on the posting date (ISO YYYY-MM-DD). "
                "An empty string means no filter."
            ),
        ),
    ] = None,
    date_to: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive upper bound on the posting date (ISO YYYY-MM-DD). "
                "An empty string means no filter."
            ),
        ),
    ] = None,
    min_amount: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive lower bound on the absolute amount. An empty string means no filter."
            ),
        ),
    ] = None,
    max_amount: Annotated[
        str | None,
        Query(
            description=(
                "Inclusive upper bound on the absolute amount. An empty string means no filter."
            ),
        ),
    ] = None,
    description: Annotated[
        str | None,
        Query(description="Case-insensitive substring match on the description."),
    ] = None,
    currency: Annotated[
        str | None,
        Query(description="ISO-4217 code ('CLP' or 'USD')."),
    ] = None,
    category_id: Annotated[
        list[uuid.UUID] | None,
        Query(
            description=(
                "Repeatable filter — limit the partial to transactions whose "
                "category_id matches any of the supplied UUIDs."
            ),
        ),
    ] = None,
    uncategorized: Annotated[
        bool,
        Query(
            description=(
                "When true, also include transactions whose category_id is "
                "NULL or whose low_confidence flag is true."
            ),
        ),
    ] = False,
) -> HTMLResponse:
    """Render just the ``<tr>`` rows of the transactions table.

    This is the HTMX-friendly endpoint. The filter form posts
    (via ``hx-get``) to this URL and the response is swapped
    into ``#transaction-list-body`` by HTMX — no full page
    reload, no client-side templating, no JSON-to-DOM.

    The query delegates to :func:`_query_transactions` so a
    refresh of the full page and a HTMX filter request are
    guaranteed to return the same rows. The category list is
    loaded via :func:`_list_categories` so the per-row
    ``<select>`` markup stays meaningful when the partial is
    re-rendered (e.g. on first paint or after a PATCH swap).
    """
    # Fix 3: shared empty-string tolerance with the page (see
    # :func:`parse_optional_date`).
    transactions = await _query_transactions(
        session,
        statement_id=statement_id,
        date_from=parse_optional_date(date_from, field="date_from"),
        date_to=parse_optional_date(date_to, field="date_to"),
        min_amount=parse_optional_decimal(min_amount, field="min_amount"),
        max_amount=parse_optional_decimal(max_amount, field="max_amount"),
        description=description,
        currency=currency,
        category_id=category_id,
        uncategorized=uncategorized,
    )
    categories = await _list_categories(session)

    context: dict[str, Any] = {
        "transactions": transactions,
        "categories": categories,
        "error": None,
    }
    return templates.TemplateResponse(
        request=request,
        name="partials/transactions_table.html",
        context=context,
    )


# ---------------------------------------------------------------------------
# Card registration
# ---------------------------------------------------------------------------


@web_router.get(
    "/cards",
    response_class=HTMLResponse,
    summary="Card registration form and registered-card list",
    responses={
        200: {
            "description": "Server-rendered form and card list with card IDs.",
            "content": {"text/html": {}},
        },
    },
)
async def cards_page(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> HTMLResponse:
    """Render the card registration form and the existing cards."""
    return await _render_cards_page(request, session)


@web_router.post(
    "/cards",
    response_class=HTMLResponse,
    response_model=None,
    summary="Register one or two currency cards from the HTML form",
    status_code=303,
    responses={
        303: {"description": "Cards created; redirect back to GET /cards."},
        422: {
            "description": "Validation or bank error; the form is re-rendered with safe values.",
            "content": {"text/html": {}},
        },
    },
)
async def cards_create(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> HTMLResponse | RedirectResponse:
    """Validate the form, register cards via the shared service, and redirect."""
    form_data = await request.form()
    raw_bank_id = str(form_data.get("bank_id", "")).strip()
    raw_cardholder = str(form_data.get("cardholder", "")).strip()
    raw_last_four = str(form_data.get("last_four", "")).strip()
    raw_limit_clp = str(form_data.get("limit_CLP", "")).strip()
    raw_limit_usd = str(form_data.get("limit_USD", "")).strip()
    submitted_currencies = [str(value) for value in form_data.getlist("currencies")]
    unsupported_currencies = sorted(
        {code for code in submitted_currencies if code not in {"CLP", "USD"}}
    )
    selected_currencies = {
        code for code in submitted_currencies if code in {"CLP", "USD"}
    }
    preserved_form: dict[str, Any] = {
        "bank_id": raw_bank_id,
        "cardholder": raw_cardholder,
        "last_four": raw_last_four if len(raw_last_four) <= 4 else "",
        "currencies": {
            "CLP": "CLP" in selected_currencies,
            "USD": "USD" in selected_currencies,
        },
        "limit_CLP": raw_limit_clp,
        "limit_USD": raw_limit_usd,
    }

    errors: list[str] = []
    if unsupported_currencies:
        errors.append(
            "Selecciona solo monedas CLP o USD; no se registró ninguna tarjeta."
        )
    for code, raw_limit in (("CLP", raw_limit_clp), ("USD", raw_limit_usd)):
        if code not in selected_currencies and raw_limit:
            errors.append(
                f"Ingresaste un cupo {code} sin marcar {code}. Marca {code} o borra el cupo."
            )

    if errors:
        return await _render_cards_page(
            request,
            session,
            form=preserved_form,
            errors=errors,
            status_code=422,
        )

    currencies: dict[str, str | None] = {
        "CLP": raw_limit_clp or None,
        "USD": raw_limit_usd or None,
    }
    currencies = {
        code: limit for code, limit in currencies.items() if code in selected_currencies
    }

    try:
        payload = CardRegistration.model_validate(
            {
                "bank_id": raw_bank_id,
                "cardholder": raw_cardholder,
                "last_four": raw_last_four,
                "currencies": currencies,
            }
        )
    except ValidationError as exc:
        return await _render_cards_page(
            request,
            session,
            form=preserved_form,
            errors=_friendly_card_errors(exc),
            status_code=422,
        )

    try:
        await register_cards(session, payload)
    except BankNotFoundError:
        await session.rollback()
        return await _render_cards_page(
            request,
            session,
            form=preserved_form,
            errors=["El banco seleccionado no está disponible. Elige un banco activo."],
            status_code=422,
        )

    return RedirectResponse(url="/cards", status_code=303)


# ---------------------------------------------------------------------------
# Dashboard (Phase 3, PR #10)
# ---------------------------------------------------------------------------


#: Period picker options exposed to the UI. ``0`` = current month
#: only (the dashboard always pivots on the current month for
#: the single-period KPIs), ``3`` / ``6`` / ``12`` = rolling
#: windows, ``-1`` = all-time (the "no upper bound" sentinel the
#: service handles via ``range_months=0``).
_DASHBOARD_RANGE_OPTIONS: tuple[int, ...] = (0, 3, 6, 12, -1)

#: Default period picker value. ``0`` = current month, which is
#: the spec scenario "Period picker defaults to the current
#: month".
_DASHBOARD_DEFAULT_RANGE: int = 0

#: Sentinel passed to the service as ``range_months=0`` when the
#: user picks "Todo el historial" (the picker sends ``-1``). The
#: service treats ``0`` as all-time; the negative value is a UI
#: convenience so the picker can keep the "default = current
#: month = 0" semantic.
_DASHBOARD_ALL_TIME: int = -1


def _parse_range_option(value: int) -> int:
    """Normalise the period picker value to a service-friendly int.

    The picker ships ``-1`` for "all-time" (the spec scenario
    "Period picker defaults to the current month" lets us keep
    the default as the natural number ``0``); the service
    expects ``0`` to mean all-time. The other values
    (``3`` / ``6`` / ``12``) pass through unchanged.
    """
    if value == _DASHBOARD_ALL_TIME:
        return 0
    if value not in _DASHBOARD_RANGE_OPTIONS:
        # Defensive: the picker restricts the options, so an
        # out-of-set value is a programming error. Fall back
        # to the current-month default rather than 400 — the
        # API surface validates the same set on
        # ``/api/v1/dashboard/*`` already.
        return _DASHBOARD_DEFAULT_RANGE
    return value


def _current_period() -> str:
    """Return the current month as an ISO ``YYYY-MM`` string.

    The dashboard pivots on the current month for the KPI
    sections; the rolling window and the all-time sections
    use the service's own window logic. Centralised so the
    initial render and the partial refresh always agree on
    the "now" anchor.
    """
    today = date_typ.today()
    return f"{today.year:04d}-{today.month:02d}"


def _parse_dashboard_period(period: str) -> date_typ:
    try:
        return YearMonth.parse(period).first_day()
    except ValueError:
        return date_typ.today().replace(day=1)


def _card_label(card_id: str, cards: list[CreditCard]) -> str:
    """Return the human-readable label for the active card filter.

    ``"all"`` returns "Todas las tarjetas"; a UUID string returns
    ``"<bank> - <masked>"`` for the matching card. Unknown or
    inactive card ids, and malformed ids, get a safe neutral label;
    raw query values are never echoed. Card filtering itself is
    unchanged.
    """
    if card_id == "all":
        return "Todas las tarjetas"
    try:
        card_uuid = uuid.UUID(card_id)
    except ValueError:
        return "Tarjeta no disponible"
    for card in cards:
        if card.id == card_uuid:
            bank_name = strip_seed_provenance(card.bank.display_name)
            return f"{bank_name} - {card.card_number_masked} ({card.currency})"
    return "Tarjeta no disponible"


def _parse_card_filter(card_id: str) -> uuid.UUID | Literal["all"]:
    """Parse a ``card_id`` query param to a UUID or the ``"all"`` sentinel.

    The web layer is forgiving: an invalid value falls back
    to ``"all"`` instead of raising an HTTPException so a
    tampered URL still renders a meaningful page. The API
    endpoints return 400 for the same input — the JSON
    surface is strict, the HTML surface is friendly. Mirrors
    :func:`app.api.v1.dashboard._parse_card_id` for the
    accept-set; differs only in the failure mode.
    """
    if card_id == "all":
        return "all"
    if not card_id:
        return "all"
    try:
        return uuid.UUID(card_id)
    except ValueError:
        return "all"


async def _earliest_transaction_date(
    session: AsyncSession,
    *,
    card_id: uuid.UUID | Literal["all"],
) -> date_typ | None:
    stmt = select(func.min(Transaction.date))
    if card_id != "all":
        stmt = stmt.join(Transaction.statement).where(Statement.credit_card_id == card_id)
    return await session.scalar(stmt)


async def _dashboard_context(
    request: Request,
    session: AsyncSession,
    *,
    selection: DashboardSelection,
    full_page: bool,
) -> dict[str, Any]:
    cards = await _list_active_cards(session)
    card_label_text = _card_label(str(selection.card_id), cards)
    labels = selection.labels(card_name=card_label_text)
    earliest = await _earliest_transaction_date(session, card_id=selection.card_id)
    window_start, window_end = resolve_window(
        selection,
        today=date_typ.today(),
        earliest=earliest,
    )
    service = DashboardService(session)
    period_date = selection.period.first_day()
    summary = await service.summary(
        period=period_date,
        range_months=selection.range_mode.api_range(),
        card_id=selection.card_id,
        range_mode=selection.range_mode,
    )
    # Fix 1: the categories and merchants sections aggregate over the
    # resolved window (current -> period month, ytd/all_time/rolling ->
    # the selected span) instead of silently collapsing to the period
    # month. The summary KPI already used the same resolved window.
    categories = await service.categories(
        period=period_date,
        card_id=selection.card_id,
        window_start=window_start,
        window_end=window_end,
    )
    merchants = await service.merchants(
        period=period_date,
        card_id=selection.card_id,
        window_start=window_start,
        window_end=window_end,
    )
    monthly = await service.monthly_window(
        window_start=window_start, window_end=window_end, card_id=selection.card_id
    )
    # Fix 2: the "Suscripciones" KPI card and the recurring section are
    # driven by the closed-set Subscriptions category (the recurring-rules
    # detector is LLM-dependent and unstable). Both render over the same
    # resolved window as the other sections.
    subscriptions_summary = await service.subscriptions_summary(
        window_start=window_start,
        window_end=window_end,
        card_id=selection.card_id,
    )
    subscription_rows = await service.subscriptions_transactions(
        window_start=window_start,
        window_end=window_end,
        card_id=selection.card_id,
    )
    recur_total_per_currency = subscriptions_summary["total_per_currency"]
    recur_count = int(subscriptions_summary["count"])
    recur_monthly = int(recur_total_per_currency.get("CLP", Decimal("0")))
    context: dict[str, Any] = {
        "request": request,
        "cards": cards,
        "summary": summary,
        "categories": categories,
        "merchants": merchants,
        "monthly": monthly,
        "recurring": subscription_rows,
        "period_label": labels.period_label,
        "window_label": format_window_label(window_start, window_end),
        "window_day_count": max(1, inclusive_day_count(window_start, window_end)),
        "period_iso": selection.period.iso(),
        "card_label": labels.card_label,
        "range_label": labels.range_label,
        "range_mode_options": range_mode_options(),
        "selected_period": selection.period.iso(),
        "selected_range_mode": selection.range_mode.wire_value(),
        "selected_card_id": str(selection.card_id),
        "recur_count": recur_count,
        "recur_monthly": recur_monthly,
        "recur_total_per_currency": recur_total_per_currency,
        # Only a single-month window earns the "/ mes" claim; ytd,
        # rolling_N and all_time show the plain window total.
        "recur_suffix": "/ mes" if selection.range_mode.kind == "current" else "",
        "window_start": window_start,
        "window_end": window_end,
    }
    if full_page:
        context["app_name"] = request.app.state.settings.APP_NAME
    return context


async def _list_active_cards(session: AsyncSession) -> list[CreditCard]:
    """Return every active :class:`CreditCard` row, ordered for the picker.

    The picker lists cards in ``(bank.display_name,
    card_number_masked)`` order so the user sees a stable
    alphabetical-by-bank sequence. ``bank`` is eagerly loaded
    via the model's ``lazy="joined"`` relationship so the
    template does not pay for an N+1.
    """
    result = await session.execute(
        select(CreditCard)
        .where(CreditCard.is_active.is_(True))
        .order_by(
            CreditCard.bank_id.asc(),
            CreditCard.card_number_masked.asc(),
            CreditCard.currency.asc(),
        )
    )
    return list(result.scalars().all())


@web_router.get(
    "/dashboard",
    response_class=HTMLResponse,
    summary="Phase 3 dashboard page (HTMX partials + Tailwind bars)",
    responses={
        200: {
            "description": (
                "Server-rendered dashboard page with the card picker, the period "
                "picker, and the five HTMX-loaded sections (KPIs, categories, "
                "merchants, monthly bars, recurring)."
            ),
            "content": {"text/html": {}},
        },
    },
)
async def dashboard_page(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    period: Annotated[
        str,
        Query(
            description="ISO 'YYYY-MM' period label.",
        ),
    ] = "",
    range_mode: Annotated[
        str,
        Query(description="Dashboard web range mode."),
    ] = "current",
    card_id: Annotated[
        str,
        Query(
            description=("Card filter — ``'all'`` for every card, or a UUID for a single card."),
        ),
    ] = "all",
) -> HTMLResponse:
    """Render the full ``/dashboard`` page on the first paint.

    The route handler calls :class:`DashboardService` directly
    (not the JSON API endpoints) for the initial render, so
    the first paint is one DB roundtrip per section (the
    service is the single source of truth for the
    per-currency contract and the 12-row categories
    guarantee). Subsequent picker changes hit the dedicated
    ``/dashboard/sections/*`` partial endpoints, which call
    the same service with the new filter set.

    The card filter is validated the same way the API
    endpoints validate it — non-UUID non-``"all"`` values
    fall back to ``"all"`` so a tampered URL is still safe
    (the API surface returns 400 for the same input).
    """
    period_value = period or _current_period()
    try:
        selection = parse_selection(period=period_value, card_id=card_id, range_mode=range_mode)
    except (ValueError, TypeError):
        selection = DashboardSelection(
            period=YearMonth.parse(_current_period()),
            card_id="all",
            range_mode=RangeMode.current(),
        )
    context = await _dashboard_context(request, session, selection=selection, full_page=True)
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=context,
    )


@web_router.get(
    "/dashboard/sections",
    response_class=HTMLResponse,
    summary="HTMX partial: all dashboard sections for one selection",
    include_in_schema=False,
)
async def dashboard_sections(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    period: Annotated[str, Query(description="ISO 'YYYY-MM' period label.")],
    card_id: Annotated[str, Query(description="UUID or 'all'.")] = "all",
    range_mode: Annotated[str, Query(description="Dashboard web range mode.")] = "current",
) -> HTMLResponse:
    """Render all five dashboard sections from one selection state."""
    try:
        selection = parse_selection(period=period, card_id=card_id, range_mode=range_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid dashboard filters.") from exc
    context = await _dashboard_context(request, session, selection=selection, full_page=False)
    return templates.TemplateResponse(
        request=request,
        name="partials/dashboard_sections.html",
        context=context,
    )


@web_router.get(
    "/dashboard/sections/summary",
    response_class=HTMLResponse,
    summary="HTMX partial: KPI grid for the dashboard",
    include_in_schema=False,
)
async def dashboard_section_summary(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    period: Annotated[str, Query(description="ISO 'YYYY-MM' month label.")],
    range_months: Annotated[
        int, Query(alias="range", description="Lookback window in months.")
    ] = 6,
    card_id: Annotated[str, Query(description="UUID or 'all'.")] = "all",
) -> HTMLResponse:
    """HTMX partial: render the KPI grid for the requested period.

    The partial reuses the same template the page's initial
    paint inlines, so the picker change and the first paint
    are guaranteed to look identical.
    """
    del range_months  # the summary itself does not use the range
    try:
        year_str, month_str = period.split("-")
        period_date = date_typ(int(year_str), int(month_str), 1)
    except (ValueError, AttributeError):
        period_date = date_typ.today().replace(day=1)
        period = f"{period_date.year:04d}-{period_date.month:02d}"
    cards = await _list_active_cards(session)
    parsed_card_id = _parse_card_filter(card_id)
    service = DashboardService(session)
    summary = await service.summary(period=period_date, card_id=parsed_card_id)

    # Fix 2: the ``Suscripciones`` KPI card is driven by the closed-set
    # Subscriptions category (the recurring-rules detector is
    # LLM-dependent and unstable). This partial is month-scoped (it
    # receives no ``range_mode``), so the window is the period month.
    month_start = period_date.replace(day=1)
    last_day = calendar.monthrange(period_date.year, period_date.month)[1]
    month_end = period_date.replace(day=last_day)
    subscriptions = await service.subscriptions_summary(
        window_start=month_start,
        window_end=month_end,
        card_id=parsed_card_id,
    )
    recur_total_per_currency = subscriptions["total_per_currency"]
    recur_count = int(subscriptions["count"])
    recur_monthly = int(recur_total_per_currency.get("CLP", Decimal("0")))

    context: dict[str, Any] = {
        "summary": summary,
        "period_label": period,
        "card_label": _card_label(card_id, cards),
        "range_label": "",
        "recur_count": recur_count,
        "recur_monthly": recur_monthly,
        "recur_total_per_currency": recur_total_per_currency,
    }
    return templates.TemplateResponse(
        request=request,
        name="partials/dashboard_summary.html",
        context=context,
    )


@web_router.get(
    "/dashboard/sections/categories",
    response_class=HTMLResponse,
    summary="HTMX partial: 12 closed-set category rows",
    include_in_schema=False,
)
async def dashboard_section_categories(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    period: Annotated[str, Query(description="ISO 'YYYY-MM' month label.")],
    range_months: Annotated[
        int, Query(alias="range", description="Lookback window in months.")
    ] = 6,
    card_id: Annotated[str, Query(description="UUID or 'all'.")] = "all",
) -> HTMLResponse:
    """HTMX partial: render the 12 closed-set category rows."""
    del range_months
    try:
        year_str, month_str = period.split("-")
        period_date = date_typ(int(year_str), int(month_str), 1)
    except (ValueError, AttributeError):
        period_date = date_typ.today().replace(day=1)
        period = f"{period_date.year:04d}-{period_date.month:02d}"
    cards = await _list_active_cards(session)
    parsed_card_id = _parse_card_filter(card_id)
    service = DashboardService(session)
    categories = await service.categories(period=period_date, card_id=parsed_card_id)
    context: dict[str, Any] = {
        "categories": categories,
        "period_label": period,
        "card_label": _card_label(card_id, cards),
    }
    return templates.TemplateResponse(
        request=request,
        name="partials/dashboard_categories.html",
        context=context,
    )


@web_router.get(
    "/dashboard/sections/merchants",
    response_class=HTMLResponse,
    summary="HTMX partial: top-N merchants for the period",
    include_in_schema=False,
)
async def dashboard_section_merchants(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    period: Annotated[str, Query(description="ISO 'YYYY-MM' month label.")],
    range_months: Annotated[
        int, Query(alias="range", description="Lookback window in months.")
    ] = 6,
    card_id: Annotated[str, Query(description="UUID or 'all'.")] = "all",
) -> HTMLResponse:
    """HTMX partial: render the top-N merchants for the period."""
    del range_months
    try:
        year_str, month_str = period.split("-")
        period_date = date_typ(int(year_str), int(month_str), 1)
    except (ValueError, AttributeError):
        period_date = date_typ.today().replace(day=1)
        period = f"{period_date.year:04d}-{period_date.month:02d}"
    cards = await _list_active_cards(session)
    parsed_card_id = _parse_card_filter(card_id)
    service = DashboardService(session)
    merchants = await service.merchants(period=period_date, card_id=parsed_card_id)
    context: dict[str, Any] = {
        "merchants": merchants,
        "period_label": period,
        "card_label": _card_label(card_id, cards),
    }
    return templates.TemplateResponse(
        request=request,
        name="partials/dashboard_merchants.html",
        context=context,
    )


@web_router.get(
    "/dashboard/sections/monthly",
    response_class=HTMLResponse,
    summary="HTMX partial: monthly Tailwind bar chart",
    include_in_schema=False,
)
async def dashboard_section_monthly(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    range_months: Annotated[
        int, Query(alias="range", description="Lookback window in months.")
    ] = 6,
    card_id: Annotated[str, Query(description="UUID or 'all'.")] = "all",
) -> HTMLResponse:
    """HTMX partial: render the monthly Tailwind bar chart."""
    normalised = _parse_range_option(range_months)
    parsed_card_id = _parse_card_filter(card_id)
    cards = await _list_active_cards(session)
    service = DashboardService(session)
    monthly = await service.monthly(range_months=normalised, card_id=parsed_card_id)
    range_label_map = {0: "Mes actual", 3: "3 meses", 6: "6 meses", 12: "12 meses"}
    if normalised == 0 and range_months != 0:
        range_label = "Todo el historial"
    elif normalised == 0:
        range_label = range_label_map[0]
    else:
        range_label = range_label_map.get(normalised, f"{normalised} meses")
    context: dict[str, Any] = {
        "monthly": monthly,
        "card_label": _card_label(card_id, cards),
        "range_label": range_label,
    }
    return templates.TemplateResponse(
        request=request,
        name="partials/dashboard_monthly.html",
        context=context,
    )


@web_router.get(
    "/dashboard/sections/recurring",
    response_class=HTMLResponse,
    summary="HTMX partial: active recurring rules for the period",
    include_in_schema=False,
)
async def dashboard_section_recurring(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    period: Annotated[str, Query(description="ISO 'YYYY-MM' month label.")],
    card_id: Annotated[str, Query(description="UUID or 'all'.")] = "all",
) -> HTMLResponse:
    """HTMX partial: render the subscription transactions for the period.

    Fix 2: the section is driven by the closed-set Subscriptions
    category instead of the recurring-rules detector. This partial is
    month-scoped (it receives no ``range_mode``), so the window is the
    period month.
    """
    try:
        year_str, month_str = period.split("-")
        period_date = date_typ(int(year_str), int(month_str), 1)
    except (ValueError, AttributeError):
        period_date = date_typ.today().replace(day=1)
        period = f"{period_date.year:04d}-{period_date.month:02d}"
    cards = await _list_active_cards(session)
    parsed_card_id = _parse_card_filter(card_id)
    service = DashboardService(session)
    month_start = period_date.replace(day=1)
    last_day = calendar.monthrange(period_date.year, period_date.month)[1]
    month_end = period_date.replace(day=last_day)
    subscriptions = await service.subscriptions_summary(
        window_start=month_start,
        window_end=month_end,
        card_id=parsed_card_id,
    )
    subscription_rows = await service.subscriptions_transactions(
        window_start=month_start,
        window_end=month_end,
        card_id=parsed_card_id,
    )
    recur_total_per_currency = subscriptions["total_per_currency"]
    context: dict[str, Any] = {
        "recurring": subscription_rows,
        "period_label": period,
        "card_label": _card_label(card_id, cards),
        "recur_count": int(subscriptions["count"]),
        "recur_monthly": int(recur_total_per_currency.get("CLP", Decimal("0"))),
        "recur_total_per_currency": recur_total_per_currency,
        "recur_suffix": "/ mes",
    }
    return templates.TemplateResponse(
        request=request,
        name="partials/dashboard_recurring.html",
        context=context,
    )


__all__ = ["TEMPLATES_DIR", "templates", "web_router"]
