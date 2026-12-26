"""Card registration and listing HTTP endpoints.

Exposes the backend for the card-registration workflow:

* :func:`list_cards` — ``GET /api/v1/cards`` returns every registered
  :class:`app.models.CreditCard` row, with the bank loaded, in a
  deterministic order. Both the JSON API and the web ``/cards`` page use
  the same service query.
* :func:`register_cards` — ``POST /api/v1/cards`` accepts one
  :class:`app.schemas.domain.CardRegistration` payload selecting CLP,
  USD, or both in a single request and returns the created cards as an
  array (``201``). Each currency becomes its own independent card with an
  optional limit; ``null`` means no limit.

Only the last four digits are accepted — never the full PAN or CVV. The
router removes rejected input values from validation errors so an invalid
request cannot echo a sensitive value back to the client.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.models.credit_card import CreditCard
from app.schemas.domain import CardRegistration, CreditCardResponse
from app.services.cards import BankNotFoundError
from app.services.cards import list_cards as list_cards_service
from app.services.cards import register_cards as register_cards_service


class _SanitizedValidationRoute(APIRoute):
    """Drop rejected input values from this router's 422 responses.

    FastAPI's default validation error payload includes the offending
    input value. Card registration payloads must never echo full PAN or
    CVV-like input, so this router emits only stable error metadata.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def sanitized_handler(request: Request) -> Response:
            try:
                return await original_handler(request)
            except RequestValidationError as exc:
                errors = [
                    {
                        "type": error.get("type"),
                        "loc": error.get("loc"),
                        "msg": error.get("msg"),
                    }
                    for error in exc.errors()
                ]
                return JSONResponse(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    content={"detail": errors},
                )

        return sanitized_handler


router: APIRouter = APIRouter(
    prefix="/cards",
    tags=["cards"],
    route_class=_SanitizedValidationRoute,
)


@router.get(
    "",
    response_model=list[CreditCardResponse],
    summary="List registered cards",
    responses={
        status.HTTP_200_OK: {
            "description": "Every registered card; may be an empty array.",
            "model": list[CreditCardResponse],
        },
    },
)
async def list_cards(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[CreditCard]:
    """Return every registered card with its bank loaded.

    Both currencies a user registered from one POST appear as separate
    cards with their own IDs and limits. The order is deterministic.
    """
    return await list_cards_service(session)


@router.post(
    "",
    response_model=list[CreditCardResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Register one or two credit cards from one payload",
    responses={
        status.HTTP_201_CREATED: {
            "description": (
                "Cards committed in CLP then USD order; one array item per "
                "requested currency."
            ),
            "model": list[CreditCardResponse],
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The supplied bank_id does not exist or is inactive.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "Invalid payload: blank cardholder, invalid last_four, unsupported "
                "currencies, invalid limits, or extra fields such as full PAN/CVV."
            ),
        },
    },
)
async def register_cards(
    payload: CardRegistration,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[CreditCard]:
    """Register one independent card per requested currency.

    ``currencies`` accepts ``CLP``, ``USD``, or both. A ``null`` limit means
    no limit; otherwise CLP limits are whole nonnegative amounts and USD
    limits have at most two decimal places. The service commits all cards
    once, so an invalid request persists nothing.
    """
    try:
        return await register_cards_service(session, payload)
    except BankNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bank {payload.bank_id} not found or inactive",
        ) from exc


__all__ = ["list_cards", "register_cards", "router"]
