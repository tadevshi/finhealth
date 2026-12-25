"""Tests for retained statement read and transaction list/update endpoints.

The PDF upload endpoint, ingestion orchestrator, PDF pipeline, and LLM
runtime were removed with JSON-only ingestion. This module retains the
shared HTTP coverage that does not depend on them:

* ``GET /api/v1/statements/{id}`` reads both legacy PDF-backed rows
  (historical data preserved) and file-free API-created rows.
* ``GET /api/v1/transactions`` filters and pagination.
* ``PATCH /api/v1/transactions/{id}`` category editing.
* The removed upload route stays out of the statements router.

Every database test uses a fresh disposable PostgreSQL database via the
``test_settings`` fixture from :mod:`tests.conftest` and creates the
schema with :func:`Base.metadata.create_all`.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.engine import create_engine
from app.db.session import get_session
from app.main import create_app
from app.models.bank import Bank
from app.models.base import Base
from app.models.credit_card import CreditCard
from app.models.statement import Statement, StatementSource, StatementStatus
from app.models.transaction import Transaction

# ---------------------------------------------------------------------------
# Database fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def seeded_engine(test_settings: Settings) -> AsyncIterator[AsyncEngine]:
    """Yield an engine with the full ORM schema created."""
    engine = create_engine(test_settings.database_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def session_factory(
    seeded_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    """Yield a session factory bound to the seeded test engine."""
    return async_sessionmaker(seeded_engine, expire_on_commit=False)


def _make_session_override(factory: async_sessionmaker[AsyncSession]):
    """Return a ``get_session`` override bound to ``factory``."""

    async def _override() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    return _override


async def _seed_legacy_pdf_statement(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """Insert a historical PDF-backed statement with three transactions.

    Legacy rows keep their file metadata and ``source=pdf``; the read
    and transaction APIs must keep serving them after the upload and
    PDF/LLM runtime were removed.
    """
    async with factory() as session:
        bank = Bank(
            name=f"legacy_bank_{uuid.uuid4().hex[:8]}",
            display_name="Legacy Bank",
            password_formula="rut_sin_dv",
        )
        card = CreditCard(
            bank=bank,
            card_number_masked="XXXX XXXX XXXX 1234",
            cardholder="JUAN PEREZ",
            currency="CLP",
        )
        statement = Statement(
            credit_card=card,
            period_start=date(2025, 5, 15),
            period_end=date(2025, 5, 22),
            statement_date=date(2025, 6, 1),
            file_path="legacy/statement.pdf",
            file_hash="a" * 64,
            source=StatementSource.PDF,
            status=StatementStatus.COMPLETED,
        )
        session.add_all([bank, card, statement])
        await session.flush()
        transactions = [
            Transaction(
                statement_id=statement.id,
                date=date(2025, 5, 15),
                description="SUPERMERCADOS LIDER",
                amount=Decimal("12450.00"),
                currency="CLP",
                category="Groceries",
                low_confidence=False,
            ),
            Transaction(
                statement_id=statement.id,
                date=date(2025, 5, 22),
                description="COMBUSTIBLE COPEC",
                amount=Decimal("35000.00"),
                currency="CLP",
                category="Transportation",
                low_confidence=False,
            ),
            Transaction(
                statement_id=statement.id,
                date=date(2025, 6, 1),
                description="PARIS 03/06",
                amount=Decimal("89900.00"),
                currency="CLP",
                category="Shopping",
                installment_number=3,
                installment_total=6,
                installment_value=Decimal("89900.00"),
                low_confidence=False,
            ),
        ]
        session.add_all(transactions)
        await session.commit()
        return statement.id, [transaction.id for transaction in transactions]


async def _seed_api_statement(
    factory: async_sessionmaker[AsyncSession],
) -> uuid.UUID:
    """Insert a file-free API-style statement and return its UUID."""
    async with factory() as session:
        bank = Bank(
            name="api_compat",
            display_name="API Compat Bank",
            password_formula="rut_sin_dv",
        )
        card = CreditCard(
            bank=bank,
            card_number_masked="XXXX XXXX XXXX 7777",
            cardholder="API USER",
            currency="CLP",
        )
        statement = Statement(
            credit_card=card,
            period_start=date(2026, 9, 1),
            period_end=date(2026, 9, 30),
            statement_date=date(2026, 10, 1),
            file_path=None,
            file_hash=None,
            source=StatementSource.API,
            status=StatementStatus.COMPLETED,
        )
        session.add_all([bank, card, statement])
        await session.commit()
        return statement.id


# ---------------------------------------------------------------------------
# HTTP integration: statement read endpoint
# ---------------------------------------------------------------------------


class TestGetStatementEndpoint:
    """The ``GET /api/v1/statements/{id}`` endpoint reads a statement."""

    @pytest.mark.asyncio
    async def test_returns_legacy_statement_with_transactions(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """A historical PDF-backed statement is still readable with file metadata."""
        statement_id, _ = await _seed_legacy_pdf_statement(session_factory)
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                get_resp = await client.get(f"/api/v1/statements/{statement_id}")
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert get_resp.status_code == 200
        body = get_resp.json()
        assert body["id"] == str(statement_id)
        assert body["status"] == "completed"
        assert len(body["transactions"]) == 3
        assert body["source"] == "pdf"
        assert body["file_path"] == "legacy/statement.pdf"
        assert body["file_hash"] == "a" * 64

    @pytest.mark.asyncio
    async def test_returns_404_for_missing_statement(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """A non-existent UUID returns 404."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                missing_id = uuid.uuid4()
                response = await client.get(f"/api/v1/statements/{missing_id}")
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 404
        assert "not found" in response.json()["detail"]


class TestGetApiStyleStatementEndpoint:
    """``GET /api/v1/statements/{id}`` must serialize file-free API rows."""

    @pytest.mark.asyncio
    async def test_returns_api_statement_with_null_files_and_source(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """An API statement exposes ``source=api`` and nullable file fields."""
        statement_id = await _seed_api_statement(session_factory)
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.get(f"/api/v1/statements/{statement_id}")
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 200
        body = response.json()
        assert body["id"] == str(statement_id)
        assert body["source"] == "api"
        assert body["file_path"] is None
        assert body["file_hash"] is None
        assert body["status"] == "completed"
        assert body["error_message"] is None


# ---------------------------------------------------------------------------
# Removed upload endpoint
# ---------------------------------------------------------------------------


class TestUploadEndpointRemoved:
    """The PDF upload entry point is no longer registered."""

    def test_statements_router_exposes_only_get_statement(self) -> None:
        """No upload route or ingestion dependency remains on the router."""
        from app.api.v1 import statements

        route_methods = {
            route.path: getattr(route, "methods", set()) for route in statements.router.routes
        }
        assert "/statements/upload" not in route_methods
        assert route_methods == {"/statements/{statement_id}": {"GET"}}
        assert not hasattr(statements, "upload_statement")
        assert not hasattr(statements, "get_ingestion_service")


# ---------------------------------------------------------------------------
# HTTP integration: list transactions
# ---------------------------------------------------------------------------


class TestListTransactionsEndpoint:
    """The ``GET /api/v1/transactions`` endpoint supports filterable lists."""

    @pytest.fixture
    async def seeded_statement(
        self,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> uuid.UUID:
        """Yield a legacy statement ID with three pre-seeded transactions."""
        statement_id, _ = await _seed_legacy_pdf_statement(session_factory)
        return statement_id

    @pytest.mark.asyncio
    async def test_list_with_no_filters(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        seeded_statement: uuid.UUID,
    ) -> None:
        """No filters returns every persisted transaction."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.get("/api/v1/transactions")
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 200
        body = response.json()
        assert isinstance(body, list)
        assert len(body) == 3

    @pytest.mark.asyncio
    async def test_list_filter_by_statement_id(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        seeded_statement: uuid.UUID,
    ) -> None:
        """``?statement_id=<uuid>`` returns only the matching rows."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.get(f"/api/v1/transactions?statement_id={seeded_statement}")
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 200
        body = response.json()
        assert len(body) == 3
        assert all(t["statement_id"] == str(seeded_statement) for t in body)

    @pytest.mark.asyncio
    async def test_list_filter_by_amount_range(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        seeded_statement: uuid.UUID,
    ) -> None:
        """``?min_amount=`` and ``?max_amount=`` bound the absolute amount."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Range [20000, 50000] → matches COMBUSTIBLE COPEC (35000)
                response = await client.get(
                    "/api/v1/transactions?min_amount=20000&max_amount=50000"
                )
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 200
        body = response.json()
        assert len(body) == 1
        assert body[0]["description"] == "COMBUSTIBLE COPEC"

    @pytest.mark.asyncio
    async def test_list_filter_by_description_substring(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        seeded_statement: uuid.UUID,
    ) -> None:
        """``?description=`` performs a case-insensitive substring match."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Case-insensitive: "paris" matches "PARIS 03/06"
                response = await client.get("/api/v1/transactions?description=paris")
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 200
        body = response.json()
        assert len(body) == 1
        assert "PARIS" in body[0]["description"]

    @pytest.mark.asyncio
    async def test_list_filter_by_date_range(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        seeded_statement: uuid.UUID,
    ) -> None:
        """``?date_from=`` and ``?date_to=`` bound the posting date."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Wide range: all three transactions
                response = await client.get(
                    "/api/v1/transactions?date_from=2025-01-01&date_to=2026-12-31"
                )
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 200
        assert len(response.json()) == 3

    @pytest.mark.asyncio
    async def test_list_pagination(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        seeded_statement: uuid.UUID,
    ) -> None:
        """``?limit=`` and ``?offset=`` paginate the result set."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Page 1: 2 rows
                page1 = await client.get("/api/v1/transactions?limit=2&offset=0")
                # Page 2: 1 row
                page2 = await client.get("/api/v1/transactions?limit=2&offset=2")
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert page1.status_code == 200
        assert page2.status_code == 200
        assert len(page1.json()) == 2
        assert len(page2.json()) == 1
        # The two pages must not overlap
        ids_page1 = {t["id"] for t in page1.json()}
        ids_page2 = {t["id"] for t in page2.json()}
        assert ids_page1.isdisjoint(ids_page2)

    @pytest.mark.asyncio
    async def test_list_rejects_invalid_limit(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        seeded_statement: uuid.UUID,
    ) -> None:
        """A ``limit`` outside ``[1, 200]`` is rejected with 422."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.get("/api/v1/transactions?limit=0")
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 422


# ---------------------------------------------------------------------------
# HTTP integration: update transaction
# ---------------------------------------------------------------------------


class TestUpdateTransactionEndpoint:
    """The ``PATCH /api/v1/transactions/{id}`` endpoint edits the category."""

    @pytest.mark.asyncio
    async def test_update_category(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """Updating a transaction's category persists the new value."""
        statement_id, transaction_ids = await _seed_legacy_pdf_statement(session_factory)
        txn_id = transaction_ids[0]
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                patch = await client.patch(
                    f"/api/v1/transactions/{txn_id}",
                    data={"category": "Dining Out"},
                )
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert patch.status_code == 200
        body = patch.json()
        assert body["id"] == str(txn_id)
        assert body["category"] == "Dining Out"

        # Round-trip: read it back via list
        app2 = create_app(test_settings)
        app2.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport2 = ASGITransport(app=app2)
            async with AsyncClient(transport=transport2, base_url="http://testserver") as client:
                list_resp = await client.get(f"/api/v1/transactions?statement_id={statement_id}")
        finally:
            app2.dependency_overrides.pop(get_session, None)
        for transaction in list_resp.json():
            if transaction["id"] == str(txn_id):
                assert transaction["category"] == "Dining Out"

    @pytest.mark.asyncio
    async def test_update_returns_404_for_missing(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """A non-existent transaction UUID returns 404."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                missing = uuid.uuid4()
                response = await client.patch(
                    f"/api/v1/transactions/{missing}",
                    data={"category": "Anything"},
                )
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 404
        assert "not found" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_update_rejects_empty_category(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """An empty category is rejected by Pydantic with 422."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Some random UUID — the body validation fails first
                response = await client.patch(
                    f"/api/v1/transactions/{uuid.uuid4()}",
                    data={"category": ""},
                )
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_update_rejects_extra_fields(
        self,
        test_settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """Fields other than ``category`` are rejected with 422."""
        app = create_app(test_settings)
        app.dependency_overrides[get_session] = _make_session_override(session_factory)
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                response = await client.patch(
                    f"/api/v1/transactions/{uuid.uuid4()}",
                    data={"category": "Dining Out", "amount": "0"},
                )
        finally:
            app.dependency_overrides.pop(get_session, None)

        assert response.status_code == 422
