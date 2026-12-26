"""Focused integration tests for the card registration web page.

Covers the server-rendered ``/cards`` page: active-bank selection,
CLP/USD currency choices with optional independent limits, listing
cards with their IDs for movement entry, friendly validation errors
with safe form preservation, PRG on success, navigation, and
currency disambiguation in the dashboard picker/labels.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.engine import create_engine
from app.models import Bank, CreditCard
from app.models.base import Base

CARDS_PATH = "/cards"


@pytest.fixture
async def session_factory(
    test_settings: Settings,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Yield a session factory for the disposable PostgreSQL test database."""
    engine = create_engine(test_settings.database_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _seed_bank(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    name: str = "banco_uno",
    display_name: str = "Banco Uno",
    is_active: bool = True,
) -> uuid.UUID:
    now = datetime.now(UTC)
    async with session_factory() as session:
        bank = Bank(
            name=name,
            display_name=display_name,
            password_formula="rut_sin_dv",
            is_active=is_active,
            created_at=now,
            updated_at=now,
        )
        session.add(bank)
        await session.commit()
        await session.refresh(bank)
        return bank.id


async def _cards(session_factory: async_sessionmaker[AsyncSession]) -> list[CreditCard]:
    async with session_factory() as session:
        result = await session.execute(select(CreditCard).order_by(CreditCard.currency.asc()))
        return list(result.scalars().all())


@pytest.mark.asyncio
async def test_cards_page_renders_form_active_banks_list_with_ids_and_no_pan_or_cvv(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    active_bank_id = await _seed_bank(
        session_factory, name="banco_activo", display_name="Banco Activo"
    )
    inactive_bank_id = await _seed_bank(
        session_factory,
        name="banco_inactivo",
        display_name="Banco Inactivo",
        is_active=False,
    )
    async with session_factory() as session:
        card = CreditCard(
            bank_id=active_bank_id,
            card_number_masked="XXXX XXXX XXXX 4321",
            cardholder="ANA PEREZ",
            currency="CLP",
            credit_limit=Decimal("750000"),
            is_active=True,
        )
        session.add(card)
        await session.commit()
        await session.refresh(card)
        card_id = card.id

    response = await client.get(CARDS_PATH)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert 'action="/cards"' in body
    assert 'method="post"' in body
    assert 'name="bank_id"' in body
    assert str(active_bank_id) in body
    assert "Banco Activo" in body
    assert str(inactive_bank_id) not in body
    assert "Banco Inactivo" not in body
    assert 'name="cardholder"' in body
    assert 'name="last_four"' in body
    assert 'name="currencies"' in body
    assert 'value="CLP"' in body
    assert 'value="USD"' in body
    assert 'name="limit_CLP"' in body
    assert 'name="limit_USD"' in body
    assert "al menos una moneda" in body
    # The full PAN and CVV are never collected.
    for forbidden in 'name="card_number"', 'name="pan"', 'name="cvv"', 'name="security_code"':
        assert forbidden not in body
    # The list exposes the card id for movement entry.
    assert str(card_id) in body
    assert "XXXX XXXX XXXX 4321" in body
    assert "ANA PEREZ" in body
    assert "750,000" in body


@pytest.mark.asyncio
async def test_post_cards_creates_independent_clp_and_usd_cards_then_redirects(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bank_id = await _seed_bank(session_factory)

    response = await client.post(
        CARDS_PATH,
        data={
            "bank_id": str(bank_id),
            "cardholder": "Ana Perez",
            "last_four": "0123",
            "currencies": ["CLP", "USD"],
            "limit_CLP": "1000000",
            "limit_USD": "250.50",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == CARDS_PATH

    cards = await _cards(session_factory)
    assert len(cards) == 2
    by_currency = {card.currency: card for card in cards}
    assert set(by_currency) == {"CLP", "USD"}
    assert by_currency["CLP"].id != by_currency["USD"].id
    assert by_currency["CLP"].bank_id == bank_id
    assert by_currency["USD"].bank_id == bank_id
    for card in cards:
        assert card.cardholder == "Ana Perez"
        assert card.card_number_masked == "XXXX XXXX XXXX 0123"
        assert card.is_active is True
    assert by_currency["CLP"].credit_limit == Decimal("1000000")
    assert by_currency["USD"].credit_limit == Decimal("250.50")

    page = (await client.get(CARDS_PATH)).text
    for card in cards:
        assert str(card.id) in page
    assert "1000000" in page or "1,000,000" in page
    assert "250.50" in page
    assert "CLP" in page and "USD" in page


@pytest.mark.asyncio
async def test_post_cards_single_currency_without_limit_creates_one_card(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bank_id = await _seed_bank(session_factory)

    response = await client.post(
        CARDS_PATH,
        data={
            "bank_id": str(bank_id),
            "cardholder": "Ana Perez",
            "last_four": "9876",
            "currencies": "USD",
            "limit_CLP": "",
            "limit_USD": "",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == CARDS_PATH
    cards = await _cards(session_factory)
    assert len(cards) == 1
    assert cards[0].currency == "USD"
    assert cards[0].credit_limit is None
    page = (await client.get(CARDS_PATH)).text
    assert str(cards[0].id) in page
    assert "Sin cupo informado" in page


@pytest.mark.asyncio
async def test_post_cards_validation_error_is_friendly_safe_and_preserves_form(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bank_id = await _seed_bank(session_factory)

    response = await client.post(
        CARDS_PATH,
        data={
            "bank_id": str(bank_id),
            "cardholder": "<script>alert(1)</script>",
            "last_four": "12",
            "currencies": "CLP",
            "limit_CLP": "10.5",
            "limit_USD": "",
        },
        follow_redirects=False,
    )

    assert response.status_code == 422
    body = response.text
    assert 'role="alert"' in body
    assert "Revisa" in body or "Ingresa" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)</script>" not in body
    assert 'value="12"' in body
    assert 'value="10.5"' in body
    assert re.search(r'value="CLP"[^>]*checked|checked[^>]*value="CLP"', body)
    assert await _cards(session_factory) == []


@pytest.mark.asyncio
async def test_post_cards_overlong_last_four_is_rejected_without_reflecting_value(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bank_id = await _seed_bank(session_factory)

    response = await client.post(
        CARDS_PATH,
        data={
            "bank_id": str(bank_id),
            "cardholder": "Ana Perez",
            "last_four": "12345",
            "currencies": "CLP",
            "limit_CLP": "",
            "limit_USD": "",
        },
        follow_redirects=False,
    )

    assert response.status_code == 422
    assert 'role="alert"' in response.text
    assert "12345" not in response.text
    assert await _cards(session_factory) == []


@pytest.mark.asyncio
async def test_post_cards_rejects_mixed_unsupported_currency_without_partial_write(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bank_id = await _seed_bank(session_factory)

    response = await client.post(
        CARDS_PATH,
        data={
            "bank_id": str(bank_id),
            "cardholder": "Ana Perez",
            "last_four": "1234",
            "currencies": ["CLP", "EUR"],
            "limit_CLP": "100000",
            "limit_USD": "",
        },
        follow_redirects=False,
    )

    assert response.status_code == 422
    assert 'role="alert"' in response.text
    assert "CLP" in response.text and "USD" in response.text
    assert await _cards(session_factory) == []


@pytest.mark.asyncio
async def test_post_cards_rejects_limit_for_unselected_currency_without_silent_loss(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bank_id = await _seed_bank(session_factory)

    response = await client.post(
        CARDS_PATH,
        data={
            "bank_id": str(bank_id),
            "cardholder": "Ana Perez",
            "last_four": "1234",
            "currencies": "CLP",
            "limit_CLP": "",
            "limit_USD": "250.50",
        },
        follow_redirects=False,
    )

    assert response.status_code == 422
    assert 'role="alert"' in response.text
    assert "USD" in response.text
    assert 'value="250.50"' in response.text
    assert await _cards(session_factory) == []


@pytest.mark.asyncio
async def test_null_limit_is_labeled_distinctly_from_zero(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bank_id = await _seed_bank(session_factory)
    async with session_factory() as session:
        zero_card = CreditCard(
            bank_id=bank_id,
            card_number_masked="XXXX XXXX XXXX 1111",
            cardholder="ZERO LIMIT",
            currency="CLP",
            credit_limit=Decimal("0"),
            is_active=True,
        )
        null_card = CreditCard(
            bank_id=bank_id,
            card_number_masked="XXXX XXXX XXXX 2222",
            cardholder="NULL LIMIT",
            currency="USD",
            credit_limit=None,
            is_active=True,
        )
        session.add_all([zero_card, null_card])
        await session.commit()
        await session.refresh(zero_card)
        await session.refresh(null_card)
        zero_id = zero_card.id
        null_id = null_card.id

    page = (await client.get(CARDS_PATH)).text
    zero_row = re.search(
        rf'<li[^>]*data-card-id="{re.escape(str(zero_id))}"[\s\S]*?</li>', page
    )
    null_row = re.search(
        rf'<li[^>]*data-card-id="{re.escape(str(null_id))}"[\s\S]*?</li>', page
    )
    assert zero_row is not None and null_row is not None
    assert "$ 0" in zero_row.group(0)
    assert "Sin cupo informado" not in zero_row.group(0)
    assert "Sin cupo informado" in null_row.group(0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "error_fragment"),
    [
        ({"currencies": []}, "moneda"),
        ({"cardholder": "   "}, "titular"),
        ({"last_four": "abcd"}, "4 dígitos"),
        ({"currencies": "CLP", "limit_CLP": "-1"}, "cupo"),
        ({"currencies": "USD", "limit_USD": "1.234"}, "cupo"),
        ({"currencies": "CLP", "limit_CLP": "abc"}, "cupo"),
    ],
)
async def test_post_cards_rejects_invalid_payloads_without_writes(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    overrides: dict[str, object],
    error_fragment: str,
) -> None:
    bank_id = await _seed_bank(session_factory)
    data: dict[str, object] = {
        "bank_id": str(bank_id),
        "cardholder": "Ana Perez",
        "last_four": "1234",
        "currencies": "CLP",
        "limit_CLP": "",
        "limit_USD": "",
    }
    data.update(overrides)

    response = await client.post(CARDS_PATH, data=data, follow_redirects=False)

    assert response.status_code == 422
    assert 'role="alert"' in response.text
    assert error_fragment.lower() in response.text.lower()
    assert await _cards(session_factory) == []


@pytest.mark.asyncio
async def test_post_cards_unknown_or_inactive_bank_is_friendly_and_writes_nothing(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    inactive_bank_id = await _seed_bank(
        session_factory,
        name="inactivo",
        display_name="Banco Inactivo",
        is_active=False,
    )

    for bank_id in (str(uuid.uuid4()), str(inactive_bank_id)):
        response = await client.post(
            CARDS_PATH,
            data={
                "bank_id": bank_id,
                "cardholder": "Ana Perez",
                "last_four": "1234",
                "currencies": "CLP",
                "limit_CLP": "",
                "limit_USD": "",
            },
            follow_redirects=False,
        )
        assert response.status_code == 422
        assert 'role="alert"' in response.text
        assert "banco" in response.text.lower()
        assert await _cards(session_factory) == []


@pytest.mark.asyncio
async def test_cards_navigation_is_present_and_active_in_shared_nav(
    client: AsyncClient,
) -> None:
    transactions = (await client.get("/transactions")).text
    assert 'href="/cards"' in transactions

    cards = (await client.get(CARDS_PATH)).text
    nav_start = cards.index('data-testid="shared-navigation"')
    nav_end = cards.index("</nav>", nav_start)
    nav = cards[nav_start:nav_end]
    link_start = nav.index('<a href="/cards"')
    link_end = nav.index("</a>", link_start)
    assert 'aria-current="page"' in nav[link_start:link_end]


@pytest.mark.asyncio
async def test_dashboard_picker_and_labels_distinguish_same_last_four_by_currency(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bank_id = await _seed_bank(session_factory, name="banco_dash", display_name="Banco Dash")
    async with session_factory() as session:
        clp_card = CreditCard(
            bank_id=bank_id,
            card_number_masked="XXXX XXXX XXXX 4321",
            cardholder="ANA PEREZ",
            currency="CLP",
            credit_limit=None,
            is_active=True,
        )
        usd_card = CreditCard(
            bank_id=bank_id,
            card_number_masked="XXXX XXXX XXXX 4321",
            cardholder="ANA PEREZ",
            currency="USD",
            credit_limit=None,
            is_active=True,
        )
        session.add_all([clp_card, usd_card])
        await session.commit()
        await session.refresh(clp_card)
        await session.refresh(usd_card)
        clp_id = clp_card.id
        usd_id = usd_card.id

    page = (await client.get("/dashboard")).text
    option_labels: dict[str, str] = {}
    for card_id in (clp_id, usd_id):
        match = re.search(
            rf'<option value="{re.escape(str(card_id))}"[^>]*>\s*(.*?)\s*</option>',
            page,
            re.DOTALL,
        )
        assert match is not None
        option_labels[str(card_id)] = re.sub(r"\s+", " ", match.group(1)).strip()
    assert "CLP" in option_labels[str(clp_id)]
    assert "USD" in option_labels[str(usd_id)]
    assert "XXXX XXXX XXXX 4321" in option_labels[str(clp_id)]
    assert "XXXX XXXX XXXX 4321" in option_labels[str(usd_id)]

    sections = (
        await client.get(
            "/dashboard/sections",
            params={"period": "2026-07", "card_id": str(clp_id), "range_mode": "current"},
        )
    ).text
    assert "Tarjeta:" in sections
    assert "(CLP)" in sections
