"""Additive migration: nullable per-card credit limit.

Revision ID: 0004_card_credit_limit
Revises: 0003_card_payments_category

Upgrade: adds nullable ``credit_limit NUMERIC(18, 2)`` to
``credit_cards``. Existing rows keep every other column untouched and
receive ``NULL`` (no limit).

Downgrade: drops only ``credit_limit``, preserving card rows and the
rest of the schema.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_card_credit_limit"
down_revision: str | Sequence[str] | None = "0003_card_payments_category"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the nullable ``credit_limit`` column to ``credit_cards``."""
    op.add_column(
        "credit_cards",
        sa.Column("credit_limit", sa.Numeric(precision=18, scale=2), nullable=True),
    )


def downgrade() -> None:
    """Drop only ``credit_limit`` from ``credit_cards``."""
    op.drop_column("credit_cards", "credit_limit")
