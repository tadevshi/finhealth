"""Focused API and service tests for card registration.

Covers the delegated backend contract: ``GET/POST /api/v1/cards``,
``app.schemas.domain.CardRegistration``, and the ``app.services.cards``
registration/listing service. Every test runs against the disposable
PostgreSQL database supplied by :mod:`tests.conftest`; durable-state
assertions use an engine bound to that same temporary database.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.db.session import create_session_factory
from app.models import Bank, CreditCard

CARDS_PATH = "/api/v1/cards"


def _session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Build a session factory over the test engine."""
    return create_session_factory(engine)


async def _seed_bank(
    engine: AsyncEngine,
    *,
    name: str = "banco_uno",
    display_name: str = "Banco Uno",
    is_active: bool = True,
) -> uuid.UUID:
    """Seed one bank and return its UUID."""
    factory = _session_factory(engine)
    async with factory() as session:
        bank = Bank(
            name=name,
            display_name=display_name,
            password_formula="rut_sin_dv",
            is_active=is_active,
        )
        session.add(bank)
        await session.commit()
        await session.refresh(bank)
        return bank.id


async def _cards(engine: AsyncEngine) -> list[CreditCard]:
    """Read all persisted cards from a fresh session."""
    factory = _session_factory(engine)
    async with factory() as session:
        result = await session.execute(select(CreditCard).order_by(CreditCard.currency.asc()))
        return list(result.scalars().all())


async def _card_count(engine: AsyncEngine) -> int:
    """Count persisted cards from a fresh session."""
    factory = _session_factory(engine)
    async with factory() as session:
        result = await session.execute(select(func.count()).select_from(CreditCard))
        return int(result.scalar_one())


def _payload(bank_id: uuid.UUID, **overrides: object) -> dict[str, object]:
    """Valid registration payload with optional overrides."""
    payload: dict[str, object] = {
        "bank_id": str(bank_id),
        "cardholder": "ANA PEREZ",
        "last_four": "0123",
        "currencies": {"CLP": 1000000},
    }
    payload.update(overrides)
    return payload


class TestCardRoutes:
    async def test_list_cards_returns_empty_array_initially(
        self, client: AsyncClient, engine: AsyncEngine
    ) -> None:
        """GET /api/v1/cards is always an array, even before any card exists."""
        response = await client.get(CARDS_PATH)
        assert response.status_code == 200
        assert response.json() == []
        assert await _card_count(engine) == 0

    async def test_post_cards_creates_clp_and_usd_in_deterministic_order(
        self, client: AsyncClient, engine: AsyncEngine
    ) -> None:
        """Both currencies create independent cards; payload key order is ignored."""
        bank_id = await _seed_bank(engine)

        response = await client.post(
            CARDS_PATH,
            json=_payload(
                bank_id,
                last_four="0123",
                currencies={"USD": "250.50", "CLP": 1000000},
            ),
        )

        assert response.status_code == 201
        body = response.json()
        assert isinstance(body, list)
        assert [card["currency"] for card in body] == ["CLP", "USD"]
        assert body[0]["bank_id"] == str(bank_id)
        assert body[0]["card_number_masked"] == "XXXX XXXX XXXX 0123"
        assert body[0]["cardholder"] == "ANA PEREZ"
        assert body[0]["credit_limit"] == "1000000.00"
        assert body[0]["is_active"] is True
        assert body[1]["currency"] == "USD"
        assert body[1]["credit_limit"] == "250.50"
        assert body[0]["id"] != body[1]["id"]
        uuid.UUID(body[0]["id"])
        uuid.UUID(body[1]["id"])

        listed = await client.get(CARDS_PATH)
        assert listed.status_code == 200
        listed_body = listed.json()
        assert [card["currency"] for card in listed_body] == ["CLP", "USD"]
        assert [card["id"] for card in listed_body] == [body[0]["id"], body[1]["id"]]
        for required in (
            "id",
            "bank_id",
            "card_number_masked",
            "cardholder",
            "currency",
            "credit_limit",
            "is_active",
        ):
            assert required in listed_body[0]

    async def test_post_cards_single_currency_null_limit_and_leading_zero(
        self, client: AsyncClient, engine: AsyncEngine
    ) -> None:
        """Null means no limit; a leading zero in last_four survives masking."""
        bank_id = await _seed_bank(engine)
        response = await client.post(
            CARDS_PATH,
            json=_payload(bank_id, last_four="0007", currencies={"USD": None}),
        )
        assert response.status_code == 201
        body = response.json()
        assert len(body) == 1
        assert body[0]["currency"] == "USD"
        assert body[0]["credit_limit"] is None
        assert body[0]["card_number_masked"] == "XXXX XXXX XXXX 0007"
        persisted = await _cards(engine)
        assert len(persisted) == 1
        assert persisted[0].card_number_masked == "XXXX XXXX XXXX 0007"
        assert persisted[0].credit_limit is None

    async def test_post_cards_accepts_zero_limits_and_independent_currencies(
        self, client: AsyncClient, engine: AsyncEngine
    ) -> None:
        """Zero is a valid nonnegative limit and omitted currencies are not created."""
        bank_id = await _seed_bank(engine)
        response = await client.post(
            CARDS_PATH,
            json=_payload(bank_id, currencies={"CLP": 0, "USD": "0.00"}),
        )
        assert response.status_code == 201
        body = response.json()
        assert [card["currency"] for card in body] == ["CLP", "USD"]
        assert [card["credit_limit"] for card in body] == ["0.00", "0.00"]

    @pytest.mark.parametrize(
        "bad_payload",
        [
            {"cardholder": "   "},
            {"cardholder": ""},
            {"last_four": "4111111111110123"},
            {"last_four": "123"},
            {"last_four": "12345"},
            {"last_four": "12a4"},
            {"last_four": 1234},
            {"currencies": {}},
            {"currencies": {"EUR": 100}},
            {"currencies": {"CLP": None, "EUR": 1}},
            {"currencies": {"CLP": -1}},
            {"currencies": {"CLP": "10.5"}},
            {"currencies": {"CLP": 10.5}},
            {"currencies": {"USD": "-0.01"}},
            {"currencies": {"USD": "1.234"}},
            {"currencies": {"USD": "abc"}},
            {"currencies": {"USD": True}},
            {"currencies": {"CLP": None, "USD": "10.999"}},
        ],
    )
    async def test_post_cards_validation_errors_persist_nothing(
        self,
        client: AsyncClient,
        engine: AsyncEngine,
        bad_payload: dict[str, object],
    ) -> None:
        """Invalid combinations return 422 and never leave partial cards."""
        bank_id = await _seed_bank(engine)
        response = await client.post(CARDS_PATH, json=_payload(bank_id, **bad_payload))
        assert response.status_code == 422
        assert await _card_count(engine) == 0

    async def test_post_cards_missing_required_fields_returns_422(
        self, client: AsyncClient, engine: AsyncEngine
    ) -> None:
        """Missing bank_id/cardholder/last_four/currencies are rejected."""
        bank_id = await _seed_bank(engine)
        base = _payload(bank_id)
        for field in ("bank_id", "cardholder", "last_four", "currencies"):
            payload = dict(base)
            payload.pop(field)
            response = await client.post(CARDS_PATH, json=payload)
            assert response.status_code == 422, field
        assert await _card_count(engine) == 0

    async def test_post_cards_rejects_extra_sensitive_fields_without_echo(
        self, client: AsyncClient, engine: AsyncEngine
    ) -> None:
        """Full PAN/CVV fields are rejected, never persisted, and never echoed."""
        bank_id = await _seed_bank(engine)
        full_pan = "4111111111119876"
        cvv = "8642"
        response = await client.post(
            CARDS_PATH,
            json=_payload(
                bank_id,
                card_number=full_pan,
                cvv=cvv,
            ),
        )
        assert response.status_code == 422
        assert full_pan not in response.text
        assert cvv not in response.text
        assert await _card_count(engine) == 0

        pan_as_last_four = await client.post(
            CARDS_PATH, json=_payload(bank_id, last_four=full_pan)
        )
        assert pan_as_last_four.status_code == 422
        assert full_pan not in pan_as_last_four.text
        assert await _card_count(engine) == 0

    async def test_post_cards_unknown_or_inactive_bank_returns_404_without_writes(
        self, client: AsyncClient, engine: AsyncEngine
    ) -> None:
        """Unknown and inactive banks raise a 404 domain error and persist nothing."""
        inactive_bank_id = await _seed_bank(
            engine, name="inactivo", display_name="Banco Inactivo", is_active=False
        )
        for bank_id in (uuid.uuid4(), inactive_bank_id):
            response = await client.post(CARDS_PATH, json=_payload(bank_id))
            assert response.status_code == 404
            assert await _card_count(engine) == 0

    async def test_posted_card_id_is_usable_for_transaction_creation_and_get(
        self, client: AsyncClient, engine: AsyncEngine
    ) -> None:
        """A registered card's ID is a valid parent card for JSON transaction creation."""
        bank_id = await _seed_bank(engine)
        created = await client.post(
            CARDS_PATH,
            json=_payload(bank_id, currencies={"CLP": None}),
        )
        assert created.status_code == 201
        card = created.json()[0]
        assert card["currency"] == "CLP"
        card_id = uuid.UUID(card["id"])
        statement_id = uuid.uuid4()

        transaction = await client.post(
            "/api/v1/transactions",
            json={
                "statement_id": str(statement_id),
                "statement": {
                    "credit_card_id": str(card_id),
                    "period_start": "2026-09-01",
                    "period_end": "2026-09-30",
                    "statement_date": "2026-10-01",
                },
                "date": "2026-09-10",
                "description": "LIDER COM 3",
                "amount": "12500.00",
                "currency": "CLP",
            },
        )
        assert transaction.status_code == 201
        assert transaction.json()["statement_id"] == str(statement_id)

        listed = await client.get(CARDS_PATH)
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()] == [card["id"]]


class TestCardService:
    async def test_register_and_list_cards_with_bank_loaded(
        self, engine: AsyncEngine
    ) -> None:
        """Service registers both currencies atomically and list preloads .bank."""
        from app.schemas.domain import CardRegistration
        from app.services.cards import list_cards, register_cards

        bank_id = await _seed_bank(engine)
        factory = _session_factory(engine)
        payload = CardRegistration.model_validate(
            _payload(bank_id, currencies={"USD": "12.30", "CLP": None})
        )
        async with factory() as session:
            created = await register_cards(session, payload)
            assert [card.currency for card in created] == ["CLP", "USD"]
            assert created[0].credit_limit is None
            assert created[1].credit_limit == Decimal("12.30")
            assert all(card.card_number_masked == "XXXX XXXX XXXX 0123" for card in created)

        async with factory() as session:
            listed = await list_cards(session)
            assert [card.currency for card in listed] == ["CLP", "USD"]
            assert all(card.bank.id == bank_id for card in listed)
            assert all("bank" not in inspect(card).unloaded for card in listed)

    async def test_register_cards_raises_bank_not_found_for_unknown_or_inactive(
        self, engine: AsyncEngine
    ) -> None:
        """The service reports unknown and inactive banks via BankNotFoundError."""
        from app.schemas.domain import CardRegistration
        from app.services.cards import BankNotFoundError, register_cards

        inactive_bank_id = await _seed_bank(
            engine, name="inactivo_svc", display_name="Inactivo", is_active=False
        )
        factory = _session_factory(engine)
        for bank_id in (uuid.uuid4(), inactive_bank_id):
            payload = CardRegistration.model_validate(_payload(bank_id))
            async with factory() as session:
                with pytest.raises(BankNotFoundError):
                    await register_cards(session, payload)
        assert await _card_count(engine) == 0
