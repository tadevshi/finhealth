"""Card registration and listing service.

Owns the two operations behind ``GET/POST /api/v1/cards`` and the web
``/cards`` page:

* :func:`register_cards` — validate the bank is active and create one
  independent :class:`app.models.CreditCard` per requested currency
  (CLP and/or USD) in a single commit. The caller supplies only the last
  four digits; the stored value follows the existing masked convention
  ``"XXXX XXXX XXXX 0123"`` (leading zeros preserved).
* :func:`list_cards` — return every registered card with its ``.bank``
  relationship loaded, in deterministic order.

No full PAN or CVV is accepted or persisted, and cards are not unique by
last four: the user may hold distinct cards sharing the same last four or
even the same bank/cardholder across CLP and USD.
"""

from __future__ import annotations

import uuid
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Bank, CreditCard
from app.schemas.domain import CardRegistration

#: Fixed creation order so response order is independent of JSON key order.
_CARD_CURRENCY_ORDER: Final[tuple[str, ...]] = ("CLP", "USD")


class BankNotFoundError(Exception):
    """Raised when registration targets an unknown or inactive bank."""

    def __init__(self, bank_id: uuid.UUID) -> None:
        self.bank_id = bank_id
        super().__init__(f"Bank {bank_id} not found or inactive")


def _masked_card_number(last_four: str) -> str:
    """Return the repository's existing masked form for ``last_four``."""
    return f"XXXX XXXX XXXX {last_four}"


async def register_cards(
    session: AsyncSession,
    payload: CardRegistration,
) -> list[CreditCard]:
    """Create one card per requested currency for an active bank.

    The bank lookup happens before any write so an unknown or inactive
    bank (:class:`BankNotFoundError`) leaves the database unchanged. All cards
    for both currencies are added and committed exactly once, preserving
    the fixed ``CLP`` then ``USD`` response order.
    """
    result = await session.execute(
        select(Bank).where(Bank.id == payload.bank_id, Bank.is_active.is_(True))
    )
    bank = result.scalar_one_or_none()
    if bank is None:
        raise BankNotFoundError(payload.bank_id)

    card_number_masked = _masked_card_number(payload.last_four)
    cards = [
        CreditCard(
            bank=bank,
            bank_id=bank.id,
            card_number_masked=card_number_masked,
            cardholder=payload.cardholder,
            currency=currency,
            credit_limit=payload.currencies[currency],
            is_active=True,
        )
        for currency in _CARD_CURRENCY_ORDER
        if currency in payload.currencies
    ]
    session.add_all(cards)
    await session.commit()
    for card in cards:
        await session.refresh(card)
    return cards


async def list_cards(session: AsyncSession) -> list[CreditCard]:
    """Return all registered cards with their ``.bank`` relationship loaded.

    Ordering is deterministic: creation time ascending, then currency,
    then primary key. Both the JSON API and the web page use this same
    service query.
    """
    result = await session.execute(
        select(CreditCard)
        .options(selectinload(CreditCard.bank))
        .order_by(
            CreditCard.created_at.asc(),
            CreditCard.currency.asc(),
            CreditCard.id.asc(),
        )
    )
    return list(result.scalars().all())


__all__ = ["BankNotFoundError", "list_cards", "register_cards"]
