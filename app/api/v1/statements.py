"""Statement-related HTTP endpoints.

The statements router exposes the read side of statements:

* :func:`get_statement` — read back a single statement (and its
  transactions) by UUID.

New statements and transactions are created through the JSON API in
:mod:`app.api.v1.transactions`. Historical PDF-backed statements remain
readable here; the upload endpoint and the PDF/LLM ingestion runtime
were removed.

Listing and editing transactions lives in the sibling
:mod:`app.api.v1.transactions` module so the URL space and the
data ownership match: statements own their files and their
period; transactions are a separate aggregate.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.session import get_session
from app.models import Statement
from app.schemas.domain import StatementResponse

router: APIRouter = APIRouter(prefix="/statements", tags=["statements"])


@router.get(
    "/{statement_id}",
    response_model=StatementResponse,
    summary="Read a single statement by UUID",
    responses={
        status.HTTP_200_OK: {
            "description": "Statement found.",
            "model": StatementResponse,
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No statement with that UUID.",
        },
    },
)
async def get_statement(
    statement_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> StatementResponse:
    """Return the statement with ``statement_id`` and its transactions.

    The endpoint uses :func:`sqlalchemy.orm.selectinload` so the
    transactions relationship is loaded in a single round-trip
    — important because the relationship is configured with
    ``lazy="selectin"`` and we want the same shape every time.

    Raises
    ------
    HTTPException
        404 when no statement matches the UUID.
    """
    result = await session.execute(
        select(Statement)
        .where(Statement.id == statement_id)
        .options(selectinload(Statement.transactions))
    )
    statement = result.scalar_one_or_none()
    if statement is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Statement {statement_id} not found",
        )
    return StatementResponse.model_validate(statement)


__all__ = [
    "get_statement",
    "router",
]
