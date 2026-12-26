"""Pydantic request/response schemas for the domain models.

Each model gets a ``Create`` schema (the data the client supplies on
``POST``) and a ``Response`` schema (the shape returned by ``GET``
endpoints). The split lets us evolve the public response shape — by
adding computed fields, aliases, or hiding internal columns —
without breaking input validation.

Money columns are typed as :class:`decimal.Decimal` and the field
is bounded by ``Decimal`` constraints on the Pydantic side. Floating
point is rejected at the boundary, which is the right place to
enforce "no float for money" — by the time a row hits the ORM the
type is already correct.
"""

from __future__ import annotations

import math
import uuid
from datetime import date as date_typ
from datetime import datetime
from decimal import Decimal, InvalidOperation

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.models.statement import StatementSource, StatementStatus

# ---------------------------------------------------------------------------
# Bank
# ---------------------------------------------------------------------------


class BankCreate(BaseModel):
    """Payload for creating a :class:`app.models.Bank` row."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=50,
        description="Short stable identifier (e.g. 'santander').",
    )
    display_name: str = Field(
        min_length=1,
        max_length=100,
        description="Human-readable name shown in the UI.",
    )
    password_formula: str = Field(
        min_length=1,
        max_length=50,
        description="Historical token describing how the bank encrypted statement PDFs.",
    )
    is_active: bool = Field(
        default=True,
        description="Whether the bank accepts new card registrations.",
    )


class BankResponse(BaseModel):
    """Shape returned when reading a :class:`app.models.Bank` row."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    display_name: str
    password_formula: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# CreditCard
# ---------------------------------------------------------------------------


class CreditCardCreate(BaseModel):
    """Payload for creating a :class:`app.models.CreditCard` row."""

    model_config = ConfigDict(extra="forbid")

    bank_id: uuid.UUID = Field(description="UUID of the issuing bank.")
    card_number_masked: str = Field(
        min_length=1,
        max_length=25,
        description="Masked card number, e.g. 'XXXX XXXX XXXX 0951'.",
    )
    cardholder: str = Field(
        min_length=1,
        max_length=100,
        description="Printed cardholder name.",
    )
    currency: str = Field(
        min_length=3,
        max_length=3,
        description="ISO-4217 currency code, e.g. 'CLP'.",
    )
    is_active: bool = Field(
        default=True,
        description="Whether the card is active for new statements.",
    )


class CreditCardResponse(BaseModel):
    """Shape returned when reading a :class:`app.models.CreditCard` row."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    bank_id: uuid.UUID
    card_number_masked: str
    cardholder: str
    currency: str
    credit_limit: Decimal | None = Field(
        default=None,
        description=(
            "Optional per-card spending limit in the card's currency; null when "
            "the user did not set a limit."
        ),
    )
    is_active: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Card registration
# ---------------------------------------------------------------------------


_MAX_CARD_LIMIT: Decimal = Decimal("9999999999999999.99")
_CARD_CURRENCIES: tuple[str, ...] = ("CLP", "USD")


def _parse_card_currency_limit(currency: str, raw_limit: object) -> Decimal | None:
    """Validate and normalise one optional currency limit.

    ``None`` means the user did not set a limit for that currency. Money
    values arrive as decimal strings or integers (never floats or bools),
    must be finite and nonnegative, must fit ``Numeric(18, 2)``, and follow
    the currency precision rule: CLP limits are whole pesos; USD limits
    have at most two decimal places.
    """
    if raw_limit is None:
        return None
    if isinstance(raw_limit, bool | float):
        raise ValueError("card limits must be decimal strings or integers, not floats")
    if isinstance(raw_limit, Decimal):
        value = raw_limit
    elif isinstance(raw_limit, int):
        value = Decimal(raw_limit)
    elif isinstance(raw_limit, str):
        try:
            value = Decimal(raw_limit.strip())
        except InvalidOperation as exc:
            raise ValueError("card limit must be a valid decimal number") from exc
    else:
        raise ValueError("card limit must be a decimal number or null")
    if not value.is_finite():
        raise ValueError("card limit must be finite")
    if value < 0:
        raise ValueError(f"{currency} limit must be nonnegative")
    if value > _MAX_CARD_LIMIT:
        raise ValueError("card limit exceeds Numeric(18, 2) capacity")
    if currency == "CLP" and value != value.to_integral_value():
        raise ValueError("CLP limit must be a whole number")
    if currency == "USD" and value != value.quantize(Decimal("0.01")):
        raise ValueError("USD limit may have at most 2 decimal places")
    return value


class CardRegistration(BaseModel):
    """Payload for registering one or two independent cards in one request.

    The client supplies only the last four digits (never the full PAN), the
    cardholder name, the issuing bank, and a ``currencies`` object with one
    or both of the keys ``CLP`` and ``USD``. Each key creates its own
    :class:`app.models.CreditCard` row; ``null`` means that currency's card
    has no spending limit. Limits are independent per currency and not
    unique across cards.
    """

    model_config = ConfigDict(extra="forbid")

    bank_id: uuid.UUID = Field(description="UUID of the issuing bank.")
    cardholder: str = Field(
        min_length=1,
        max_length=100,
        description="Printed cardholder name; must not be blank.",
    )
    last_four: str = Field(
        min_length=4,
        max_length=4,
        pattern=r"^[0-9]{4}$",
        description="Exactly four ASCII digits from the card's last four; leading zeros preserved.",
    )
    currencies: dict[str, Decimal | None] = Field(
        description=(
            "One or both keys 'CLP' and 'USD'. Values are optional nonnegative "
            "limits (CLP whole, USD at most 2 decimal places) or null for no limit."
        ),
    )

    @field_validator("cardholder")
    @classmethod
    def _reject_blank_cardholder(cls, value: str) -> str:
        """Reject whitespace-only cardholder names without echoing the input."""
        if not value.strip():
            raise ValueError("cardholder must not be blank")
        return value

    @field_validator("currencies", mode="before")
    @classmethod
    def _validate_currencies(cls, value: object) -> object:
        """Require one or both currencies and validate each optional limit."""
        if not isinstance(value, dict):
            raise ValueError("currencies must be an object with CLP and/or USD keys")
        if not value:
            raise ValueError("currencies must include CLP, USD, or both")
        parsed: dict[str, Decimal | None] = {}
        for currency, raw_limit in value.items():
            if currency not in _CARD_CURRENCIES:
                raise ValueError("currencies supports only CLP and USD")
            parsed[currency] = _parse_card_currency_limit(currency, raw_limit)
        return parsed


# ---------------------------------------------------------------------------
# Statement
# ---------------------------------------------------------------------------


class StatementCreate(BaseModel):
    """Payload for creating a :class:`app.models.Statement` row."""

    model_config = ConfigDict(extra="forbid")

    credit_card_id: uuid.UUID = Field(description="UUID of the credit card.")
    period_start: date_typ = Field(description="First day of the billing period.")
    period_end: date_typ = Field(description="Last day of the billing period (inclusive).")
    statement_date: date_typ = Field(description="Date the bank issued the statement.")
    file_path: str = Field(
        min_length=1,
        max_length=512,
        description="Path to the stored PDF for a historical PDF-backed statement.",
    )
    file_hash: str = Field(
        min_length=64,
        max_length=64,
        description="SHA-256 of the file contents, lowercase hex.",
    )


class StatementResponse(BaseModel):
    """Shape returned when reading a :class:`app.models.Statement` row.

    The statement is returned *with* its transactions so a
    single ``GET`` is enough to render a statement detail page
    on the client. The relationship is eagerly loaded by the
    endpoint (``selectinload`` for ``Statement.transactions``)
    so the Pydantic model can access the list without an extra
    round-trip.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    credit_card_id: uuid.UUID
    period_start: date_typ
    period_end: date_typ
    statement_date: date_typ
    source: StatementSource = Field(
        description=(
            "How the statement was created: ``pdf`` (legacy PDF ingestion, "
            "retained for historical rows) or ``api`` (JSON transaction "
            "creation). Statement-level creation provenance, not "
            "per-transaction origin."
        ),
    )
    file_path: str | None = Field(
        description=(
            "Path to the stored PDF for a historical PDF-backed statement; "
            "null for file-free API-created statements."
        ),
    )
    file_hash: str | None = Field(
        description=(
            "SHA-256 of the historical stored PDF contents; null for file-free "
            "API-created statements."
        ),
    )
    status: StatementStatus
    error_message: str | None
    transactions: list[TransactionResponse] = Field(
        default_factory=list,
        description="All transactions attached to this statement.",
    )
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Transaction
# ---------------------------------------------------------------------------


class StatementMetadataCreate(BaseModel):
    """Creation-only nested statement metadata for transaction creation.

    Supplied inside ``TransactionCreate.statement`` when the referenced
    ``statement_id`` does not exist yet and the request must create the
    parent atomically. The object is deliberately closed: ``id``, file
    fields, source, status, error metadata, currency and timestamps are
    server-assigned or forbidden — the ``statement_id`` outside this
    object is the sole new-parent identity. The statement date MAY fall
    outside the billing period (banks issue statements after the period
    closes); only ``period_start <= period_end`` is enforced.
    """

    model_config = ConfigDict(extra="forbid")

    credit_card_id: uuid.UUID = Field(
        description="UUID of the existing credit card the new statement belongs to."
    )
    period_start: date_typ = Field(description="First day of the billing period.")
    period_end: date_typ = Field(description="Last day of the billing period (inclusive).")
    statement_date: date_typ = Field(
        description="Date the bank issued the statement; may fall outside the period."
    )

    @model_validator(mode="after")
    def _period_is_ordered(self) -> StatementMetadataCreate:
        """Reject reversed periods; equal bounds and out-of-period dates stay valid."""
        if self.period_start > self.period_end:
            raise ValueError("period_start must be on or before period_end")
        return self


class TransactionCreate(BaseModel):
    """Payload for creating a :class:`app.models.Transaction` row."""

    model_config = ConfigDict(extra="forbid")

    statement_id: uuid.UUID = Field(description="UUID of the parent statement.")
    date: date_typ = Field(description="Posting date on the statement.")
    description: str = Field(
        min_length=1,
        max_length=500,
        description="Line-item description as it appears on the statement.",
    )
    amount: Decimal = Field(
        max_digits=15,
        decimal_places=2,
        description="Signed monetary value. Positive for charges.",
    )
    currency: str = Field(
        min_length=3,
        max_length=3,
        description="ISO-4217 currency code, e.g. 'CLP'.",
    )
    category: str | None = Field(
        default=None,
        max_length=50,
        description="Optional manual category. None until the user tags the row.",
    )
    installment_number: int | None = Field(
        default=None,
        ge=1,
        le=2147483647,
        description=(
            "Current installment number (1-indexed). Values beyond PostgreSQL"
            " INTEGER capacity are content errors, not accounting rules."
        ),
    )
    installment_total: int | None = Field(
        default=None,
        ge=1,
        le=2147483647,
        description=(
            "Total number of installments in the plan. Values beyond PostgreSQL"
            " INTEGER capacity are content errors, not accounting rules."
        ),
    )
    installment_value: Decimal | None = Field(
        default=None,
        max_digits=15,
        decimal_places=2,
        description="Per-installment value. None for one-off charges.",
    )
    category_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Optional canonical category UUID. Takes precedence over the legacy"
            " ``category`` string when supplied."
        ),
    )
    statement: StatementMetadataCreate | None = Field(
        default=None,
        description=(
            "Creation-only nested statement metadata. Null means omitted: an"
            " existing parent is referenced by ``statement_id`` only, and exactly"
            " one item per new statement carries this object."
        ),
    )
    raw_json: dict[str, object] | list[object] | None = Field(
        default=None,
        description=(
            "Legacy verbatim extraction output. Preserved for historical rows "
            "and re-derivation."
        ),
    )

    @field_validator("amount", "installment_value", mode="before")
    @classmethod
    def _reject_float_money(cls, value: object) -> object:
        """Creation-only money guard: floats, bools and non-finite values.

        JSON monetary values must arrive as decimal strings (e.g.
        ``"-1234.50"``) or integers. Fractional JSON numbers parse to Python
        floats and are rejected here, before Pydantic's Decimal coercion
        could silently accept them. Non-finite decimals (``NaN``/``Infinity``
        strings) are rejected as well — no rounding or coercion makes
        invalid input fit.
        """
        if isinstance(value, bool | float):
            raise ValueError("money values must be decimal strings or integers, not floats")
        if isinstance(value, Decimal):
            decimal_value = value
        elif isinstance(value, str):
            try:
                decimal_value = Decimal(value)
            except InvalidOperation as exc:
                raise ValueError("money values must be valid decimal strings") from exc
        elif isinstance(value, int):
            decimal_value = Decimal(value)
        else:
            return value
        if not decimal_value.is_finite():
            raise ValueError("money values must be finite")
        return decimal_value


class TransactionResponse(BaseModel):
    """Shape returned when reading a :class:`app.models.Transaction` row."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    statement_id: uuid.UUID
    date: date_typ
    description: str
    amount: Decimal
    currency: str
    category: str | None
    category_id: uuid.UUID | None
    low_confidence: bool
    installment_number: int | None
    installment_total: int | None
    installment_value: Decimal | None
    raw_json: dict[str, object] | list[object] | None
    created_at: datetime
    updated_at: datetime


class TransactionBatchCreate(BaseModel):
    """Bounded batch payload for transaction creation.

    Closed object carrying 1-200 items. The bounds are enforced here and
    defensively again at the service boundary; items are never truncated
    or split into independent commits.
    """

    model_config = ConfigDict(extra="forbid")

    transactions: list[TransactionCreate] = Field(
        min_length=1,
        max_length=200,
        description="Transaction items in input order; 1-200 items.",
    )


class TransactionBatchResponse(BaseModel):
    """Batch creation response: committed rows in input order plus the count."""

    transactions: list[TransactionResponse] = Field(
        description="Created transactions in input order.",
    )
    count: int = Field(
        description=(
            "Number of committed transactions; constructed from the response"
            " list, never supplied by the client."
        ),
    )


# ---------------------------------------------------------------------------
# Category
# ---------------------------------------------------------------------------


class CategoryResponse(BaseModel):
    """Shape returned when reading a :class:`app.models.Category` row.

    The 12 closed-set Y-NAB categories are listed by
    ``GET /api/v1/categories`` ordered by ``sort_order``. The
    response carries the stable identifier (``name``), the
    human-readable label (``display_name``), the position in
    the display order (``sort_order``), and the timestamp
    columns. The endpoint does not filter — every row is
    returned, in ``sort_order`` ascending.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    display_name: str
    sort_order: int
    created_at: datetime
    updated_at: datetime


class CategoryRenameRequest(BaseModel):
    """Body of the ``POST /api/v1/categories/{id}`` rename endpoint.

    Both fields are optional per design decision #6 — the UI can
    rename the short identifier, the human-readable label, or
    both in one call. The endpoint enforces "at least one field
    supplied" at the handler level; a body with neither field is
    rejected with 422 there.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
        description="New short stable identifier. Must not collide with another row.",
    )
    display_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="New human-readable label shown in the UI.",
    )


# ---------------------------------------------------------------------------
# Merchant
# ---------------------------------------------------------------------------


class MerchantResponse(BaseModel):
    """Shape returned when reading a :class:`app.models.merchant.Merchant` row.

    Mirrors :class:`CategoryResponse`: the closed set of canonical
    merchants is returned by ``GET /api/v1/merchants`` ordered by
    ``name`` ascending so the UI can render a ``<select>`` in one
    round-trip. The ``default_category_id`` carries the FK to
    :class:`Category` for the ``KNOWN_MERCHANT_PATTERNS`` mapping;
    ``None`` for merchants that did not match a known pattern
    (the user can re-tag them by hand).
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    default_category_id: uuid.UUID | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class MerchantAliasResponse(BaseModel):
    """Shape returned when reading a :class:`app.models.merchant.MerchantAlias` row.

    Returned by ``POST /api/v1/merchants/{id}/aliases``. The
    ``alias_text`` is the raw description the user submitted
    (preserved verbatim for audit); the ``normalized`` form is
    the :func:`app.services.merchants.normalize` result and is
    the lookup key the alias table is indexed on.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    merchant_id: uuid.UUID
    alias_text: str
    normalized: str
    source: str
    confidence: float | None
    created_at: datetime
    updated_at: datetime


class MerchantAliasCreate(BaseModel):
    """Body of the ``POST /api/v1/merchants/{id}/aliases`` endpoint.

    The body is a single ``alias_text`` field — the canonical
    ``normalized`` form is computed server-side via
    :func:`app.services.merchants.normalize` and the ``source``
    is stamped to ``"user"`` on the resulting row. The
    ``alias_text`` is bounded to ``min_length=1`` (no blank
    aliases) and ``max_length=200`` (matches the column width
    in migration 0006).
    """

    model_config = ConfigDict(extra="forbid")

    alias_text: str = Field(
        min_length=1,
        max_length=200,
        description=(
            "Raw bank description the user wants to bind to this merchant. "
            "Preserved verbatim on the row; the canonical form is computed "
            "server-side."
        ),
    )


# ---------------------------------------------------------------------------
# RecurringRule
# ---------------------------------------------------------------------------


class RecurringRuleResponse(BaseModel):
    """Shape returned when reading a :class:`app.models.recurring_rule.RecurringRule` row.

    Returned by ``GET /api/v1/recurring`` (filtered to
    ``is_active=True`` and ordered by ``last_seen_date``
    descending) and by ``PATCH /api/v1/recurring/{id}``. The
    ``confidence`` is a 0.0-1.0 score (decision #10) computed
    by the detector from occurrence count and amount
    consistency; ``period_label`` is the human-readable bucket
    name (``weekly`` / ``biweekly`` / ``monthly`` / ``quarterly``
    / ``yearly``) and ``period_days`` is the median interval
    between consecutive in-band postings. The ``amount_min``
    and ``amount_max`` define the in-band range the detector
    matched against.

    The ``confidence`` field is sanitized at the Pydantic
    boundary: non-finite values (``NaN``, ``+inf``, ``-inf``)
    are coerced to ``0.0`` before the ``Field(ge=0.0, le=1.0)``
    bound check runs (via the ``_sanitize_confidence``
    ``field_validator(mode="before")``). This is defensive —
    the detector's current algorithm never produces non-finite
    ``confidence`` values, but a future bug or a corrupt
    database row must not crash the API surface. The coerced
    ``0.0`` satisfies the bound, so no ``ValidationError`` is
    raised for any input.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    merchant_id: uuid.UUID
    period_label: str
    period_days: int
    amount_min: Decimal
    amount_max: Decimal
    currency: str
    is_active: bool
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Detector's 0.0-1.0 confidence score (decision #10).",
    )
    last_seen_date: date_typ
    occurrences: int
    created_at: datetime
    updated_at: datetime

    @field_validator("confidence", mode="before")
    @classmethod
    def _sanitize_confidence(cls, v: object) -> object:
        """Coerce non-finite floats (``NaN``, ``+inf``, ``-inf``) to ``0.0``.

        Runs in ``mode="before"`` so the sanitization executes
        *before* the ``Field(ge=0.0, le=1.0)`` constraint check.
        The detector's algorithm never produces non-finite
        ``confidence`` values, but a future bug (e.g. a
        division-by-zero in a refactored
        ``_compute_confidence``) or a corrupt database row must
        not crash the API surface. The coerced ``0.0`` is
        in-bounds, so Pydantic's constraint check is happy
        downstream. Non-float inputs (e.g. an int) are passed
        through unchanged so Pydantic's own coercion still
        applies.
        """
        if isinstance(v, float) and not math.isfinite(v):
            return 0.0
        return v


class RecurringRuleUpdate(BaseModel):
    """Body of the ``PATCH /api/v1/recurring/{id}`` endpoint.

    The body carries a single ``is_active`` flag — the only
    field the user can edit. Deactivating a rule preserves the
    ``recurring_rule_id`` FK on existing transactions
    (per design D) so the historical audit trail survives.
    The endpoint returns 200 with the updated rule, or 404
    if the UUID does not exist.
    """

    model_config = ConfigDict(extra="forbid")

    is_active: bool = Field(
        description=(
            "Whether the rule is active. The detector's upsert path "
            "ignores this flag, so a re-detected pattern always updates "
            "the same row regardless of the active state."
        ),
    )
