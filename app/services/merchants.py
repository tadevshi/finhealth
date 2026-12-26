"""Merchant normalisation and alias resolution.

Bank statements emit free-text ``description`` strings with branch
identifiers, legal suffixes, and installment markers
(``"MCDONALDS SUC 12"``, ``"S.A. PARIS 03/06"``, ``"LIDER COM 3"``).
Without a canonical merchant entity the user cannot answer
"what did I spend at Lider?" without scanning every row manually.
This module turns those descriptions into a :class:`Merchant`
identity, with an alias table for repeat lookups.

Two layers
----------

1. :data:`KNOWN_MERCHANT_PATTERNS` — a hardcoded dict mapping
   the *normalised* text of 12 well-known Chilean merchants to a
   :class:`app.models.category.Category` ``name``. The list covers
   ~70-80% of typical bank statement volume per design decision
   D1 in
   ``openspec/changes/phase-2-pr4-merchants-and-aliases/design.md``.
2. :func:`normalize` — the deterministic normaliser. Pure
   function: ``raw -> str`` (lowercase, accent-stripped,
   punctuation/digit/legal-entity-stripped). The single ``re.sub``
   uses ``\\b`` anchors for legal-entity tokens (``LTDA``,
   ``CIA``, ``SUCURSAL``, ``SUC``, ``COM``) so substrings of
   legitimate words (e.g. ``CINEMARK`` containing ``CIN``) are
   not over-stripped.
3. :class:`MerchantNormalizer` — orchestrates the deterministic
   alias-table hit-or-create flow. The optional LLM helper was
   removed with the PDF/LLM ingestion runtime; historical
   ``source='llm'`` aliases remain readable from the database.

Why a module-level constant for ``KNOWN_MERCHANT_PATTERNS``
-----------------------------------------------------------

The 12 entries are small enough to read at the top of the file
(per design decision D4 in the PR #4 design). They are also
importable for tests via
``from app.services.merchants import KNOWN_MERCHANT_PATTERNS``
so test code can assert exact membership without re-declaring
the table.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Final

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.merchant import Merchant, MerchantAlias, MerchantAliasSource

if TYPE_CHECKING:
    from app.models.category import Category


# Insert-scoped uniqueness recovery (deterministic path only): only these
# two insert sites may swallow an ``IntegrityError``; all else propagates.

_MERCHANT_NAME_UNIQUE_KEY: Final = "ix_merchants_name"
_ALIAS_TEXT_UNIQUE_KEY: Final = "merchant_aliases_alias_text_key"


def _is_target_unique_violation(exc: IntegrityError, unique_key: str) -> bool:
    """True only for a PostgreSQL unique violation on ``unique_key``.

    The asyncpg adapter exposes the SQLSTATE (23505) on the wrapped exception;
    the raw driver error carrying the violated index/constraint name is in
    ``__cause__``.
    """
    orig = exc.orig
    if getattr(orig, "sqlstate", None) != "23505":
        return False
    for candidate in (orig, getattr(orig, "__cause__", None)):
        if getattr(candidate, "constraint_name", None) == unique_key:
            return True
    return False


# ---------------------------------------------------------------------------
# KNOWN_MERCHANT_PATTERNS (D1, D4)
# ---------------------------------------------------------------------------
#
# Twelve Chilean merchants, mapped from the *normalised* alias text
# to the canonical :class:`Category.name`. The names on the *left*
# are what :func:`normalize` produces — so they are already
# lowercase, accent-free, and stripped of digits, punctuation,
# ``S.A.``, ``S.A.C.``, ``SpA``, ``LTDA``, ``CIA``, ``SUCURSAL``,
# ``SUC``, ``COM``.
# The names on the *right* must match the seeded category names
# in :mod:`app.models.category` (closed-set, 12 rows, ``name``
# column).
#
# Adding a row here is intentional. Renaming a category in
# migration 0005 requires updating this dict in the same PR — a
# reviewer can spot the inconsistency because the lookup is
# done via the ``categories_by_name`` dict at runtime, not via
# a DB FK, so a stale entry would silently miss the default
# category.


KNOWN_MERCHANT_PATTERNS: Final[dict[str, str]] = {
    # Dining Out
    "mcdonalds": "Dining Out",
    "starbucks": "Dining Out",
    # Groceries
    "lider": "Groceries",
    # Shopping
    "paris": "Shopping",
    "sodimac": "Shopping",
    "easy": "Shopping",
    "amazon": "Shopping",
    # Transportation
    "copec": "Transportation",
    "shell": "Transportation",
    "uber": "Transportation",
    # Subscriptions
    "netflix": "Subscriptions",
    "spotify": "Subscriptions",
}


# ---------------------------------------------------------------------------
# Normalisation regex
# ---------------------------------------------------------------------------
#
# The pipeline is five steps; the only non-obvious one is
# the *placeholder protect* pass between steps 2 and 3.
# Stripping ``/`` indiscriminately would destroy the
# installment marker (``"03/06"`` on a Paris receipt)
# which the spec scenario requires to survive the
# round-trip. Stripping digits indiscriminately would
# destroy the branch identifier (``"SUC 12"`` on a
# MCDONALDS receipt) which the spec scenario requires to
# be removed. The two are indistinguishable once ``/``
# is stripped, so the placeholder protect pass runs
# *first*, captures every ``NN/NN`` pattern as a
# non-digit marker, lets the punctuation + digit passes
# run, then restores the markers. The placeholders are
# encoded with a single uppercase letter index (``A=0``,
# ``B=1``, …) so the digit-strip pass never touches the
# marker itself.
#
# The legal-entity tokens (``S.A.``, ``S.A.C.``, ``SpA``,
# ``LTDA``, ``CIA``, ``SUCURSAL``, ``SUC``, ``COM``) are
# matched as whole words so substrings of legitimate words
# (e.g. ``CINEMARK`` containing ``CIN``) are not
# over-stripped (per architecture pick A in the PR #4
# explore). ``S.A.`` and ``S.A.C.`` use a
# lookbehind/lookahead for the leading and trailing
# boundary because the trailing period sits between two
# non-word characters (period and space) and therefore has
# no ``\b`` word boundary after it; the explicit lookarounds
# cover the same ground without the false negative.
# ``SpA`` uses ``\b`` because it ends in an uppercase
# letter, not a punctuation character.

_LEGAL_ENTITY_TOKENS: Final = re.compile(
    r"(?<!\w)S\.A\.C\.(?!\w)|(?<!\w)S\.A\.(?!\w)|\bSpA\b|\bLTDA\b|\bCIA\b"
    r"|\bSUCURSAL\b|\bSUC\b|\bCOM\b",
    flags=re.IGNORECASE,
)
# ``NN/NN`` patterns: the installment marker. Captured
# *before* the punctuation strip so the ``/`` is not
# eaten.
_INSTALLMENT_PATTERN: Final = re.compile(r"\d+/\d+")
# ``;,.`` plus ``/`` — every punctuation character that
# does not carry semantic value in a bank description.
# The installment protect pass above saves any ``/`` that
# is part of an ``NN/NN`` pair; the rest are stripped
# here.
_PUNCTUATION: Final = re.compile(r"[;.,/]+")
# Standalone digits (e.g. branch identifiers). The
# installment protect pass saves any digit that is part of
# an ``NN/NN`` pair; the rest are stripped here.
_DIGITS: Final = re.compile(r"\d+")
# Placeholder wrapper. The middle character is a single
# uppercase letter that encodes the index in the
# placeholders list (``A=0``, ``B=1``, …). All other
# characters are non-digits and non-punctuation so neither
# the punctuation nor the digit strip pass can eat the
# marker.
_PLACEHOLDER_RE: Final = re.compile(r"INSTML([A-Z])L")
# Index alphabet — uppercase letters cover up to 26
# installment markers per call, which is well above the
# typical 5-10 a single bank statement contains. If a
# pathological statement ever has 27+ distinct installment
# markers (e.g. 27+ different stores in the same
# statement, each with a ``NN/NN``), the index overflows
# to ``[A-Z][A-Z]`` via chained ``INSTML[A-Z]L`` tokens.
_PLACEHOLDER_ALPHABET: Final = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def normalize(raw: str) -> str:
    """Return the canonical alias-lookup key for ``raw``.

    The transformation is a five-step pipeline:

    1. NFKD + ``encode('ascii', 'ignore')`` strips diacritics so
       ``"CAFÉ"`` → ``"cafe"`` and ``"AÉROPORT"`` → ``"aeroport"``.
       The ``unicodedata.normalize('NFKD')`` form decomposes
       accented characters into a base + combining mark, and
       ``encode('ascii', 'ignore')`` drops the combining mark
       (it is non-ASCII) so the result is plain ASCII.
     2. :data:`_LEGAL_ENTITY_TOKENS` strips whole-word legal
        suffixes (``S.A.``, ``S.A.C.``, ``SpA``, ``LTDA``,
        ``CIA``, ``SUCURSAL``, ``SUC``, ``COM``). The ``\b``
        anchors keep ``"CINEMARK"`` from being matched as
        ``"CIN"`` + ``"EMARK"``.
    3. *Placeholder protect* — :data:`_INSTALLMENT_PATTERN`
       captures every ``NN/NN`` pattern (e.g. ``"03/06"``)
       and replaces it with a non-digit marker
       (``"INSTMLA L"`` for the first occurrence, etc.).
       The two subsequent passes (punctuation + digit
       stripping) cannot touch the marker because every
       character in it is non-digit and non-punctuation.
    4. :data:`_PUNCTUATION` strips the ``;,.`` and ``/``
       punctuation. The installment marker has been
       captured so the ``/`` it carried is safe; every
       other ``/`` is noise (``"MCDONALDS/PARIS"`` is
       two merchants merged on one line, not one merchant
       with a slash).
    5. :data:`_DIGITS` strips standalone digits. Branch
       identifiers (``"SUC 12"``) and serial numbers
       (``"COM 3"``) are noise — the merchant identity
       is the same across all branches. Installment
       digits are protected by the placeholder pass.
    6. *Placeholder restore* — the markers captured in
       step 3 are swapped back for the original
       ``NN/NN`` text, so the installment marker
       survives the round-trip.
    7. Lowercase.
    8. ``split()`` + ``" ".join()`` collapses runs of
       whitespace and trims leading/trailing spaces. A
       ``"MCDONALDS SUC 12"`` goes through steps 1-6 to
       ``"mcdonalds  12"`` (with a double space because
       the stripped ``SUC`` left a hole); step 8 turns it
       into ``"mcdonalds"``.

    The function is pure and deterministic — the same input
    always produces the same output, no I/O, no state.
    """
    if not raw:
        return ""
    # NFKD + ASCII strip removes diacritics ("é" -> "e", etc.).
    text = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    # Whole-word legal-entity tokens first; their removal leaves
    # an extra space that the whitespace collapse at the end
    # tidies up.
    text = _LEGAL_ENTITY_TOKENS.sub(" ", text)
    # Placeholder protect: capture every ``NN/NN`` pattern
    # so the punctuation + digit passes below do not eat
    # the installment marker. The index is encoded as a
    # single uppercase letter so the marker contains no
    # digits.
    placeholders: list[str] = []

    def _save(match: re.Match[str]) -> str:
        idx = len(placeholders)
        if idx >= len(_PLACEHOLDER_ALPHABET):
            # 26+ installment markers in one statement is
            # pathological; chained markers (one ``A`` at
            # the outer level, one ``A`` at the inner) keep
            # the index unique. The chained format is still
            # all-letters so the digit strip cannot touch
            # it. We never expect to hit this in practice.
            outer, inner = divmod(idx, len(_PLACEHOLDER_ALPHABET))
            token = f"INSTML{_PLACEHOLDER_ALPHABET[outer]}{_PLACEHOLDER_ALPHABET[inner]}L"
        else:
            token = f"INSTML{_PLACEHOLDER_ALPHABET[idx]}L"
        placeholders.append(match.group(0))
        return token

    text = _INSTALLMENT_PATTERN.sub(_save, text)
    # ``;,.`` plus ``/`` — every punctuation character that
    # does not carry semantic value. The installment
    # protect pass above saved any ``/`` that was part of
    # an ``NN/NN`` pair.
    text = _PUNCTUATION.sub(" ", text)
    # Standalone digits. The installment protect pass
    # saved any digit that was part of an ``NN/NN`` pair;
    # the rest are branch identifiers and serial numbers
    # that should not be part of the merchant identity.
    text = _DIGITS.sub(" ", text)
    # Restore the protected markers.
    if placeholders:

        def _restore(match: re.Match[str]) -> str:
            token = match.group(1)
            if len(token) == 1:
                idx = _PLACEHOLDER_ALPHABET.index(token)
            else:
                outer = _PLACEHOLDER_ALPHABET.index(token[0])
                inner = _PLACEHOLDER_ALPHABET.index(token[1])
                idx = outer * len(_PLACEHOLDER_ALPHABET) + inner
            return placeholders[idx]

        text = _PLACEHOLDER_RE.sub(_restore, text)
    text = text.lower()
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class MerchantNormalizer:
    """Deterministic hit-or-create merchant lookup.

    The optional LLM helper was removed with the PDF/LLM ingestion
    runtime; :meth:`resolve_merchant` is the complete production
    path shared by JSON transaction creation and historical read flows.

    The class is intentionally stateless (no ``__init__``
    parameters) so callers can invoke it as
    ``MerchantNormalizer().resolve_merchant(...)`` without
    having to thread an instance through. The class form is
    used (rather than free functions) so tests can swap a
    subclass or monkey-patch a single method without touching
    the rest of the call sites.
    """

    async def resolve_merchant(
        self,
        session: AsyncSession,
        description: str,
        categories_by_name: dict[str, Category],
    ) -> tuple[Merchant, bool]:
        """Resolve ``description`` to a :class:`Merchant` row.

        The flow is a two-step lookup against the alias table:

        1. Compute the canonical key via :func:`normalize` and
           query ``merchant_aliases`` for an existing row.
           A hit returns the bound :class:`Merchant` *without*
           flipping ``low_confidence`` — the alias table is the
           source of truth for repeat lookups and the
           ``low_confidence`` signal is reserved for the
           *auto-create* path (per decision #9).
        2. A miss triggers the auto-create path: the canonical
           key is looked up in
           :data:`KNOWN_MERCHANT_PATTERNS` for a default
           category, and a new :class:`Merchant` +
           :class:`MerchantAlias` pair is inserted in the same
           session. The ``low_confidence`` flag is flipped to
           ``True`` when the new merchant has no
           ``default_category_id`` (i.e. the canonical key was
           not in the known-patterns dict).

        Parameters
        ----------
        session:
            The :class:`AsyncSession` to use. Must be the same
            session that is writing the ``Transaction`` rows —
            the new merchant row is persisted on the same commit
            boundary.
        description:
            Raw bank description (e.g. ``"MCDONALDS SUC 12"``).
            Empty / whitespace-only descriptions return
            ``(None, False)`` so the caller can stamp
            ``merchant_id=NULL`` without an error.
        categories_by_name:
            ``{category.name.lower(): Category}`` dict built by
            the caller for closed-set category resolution (per
            design decision #3 — avoids N+1) and reused here
            for the ``default_category_id`` lookup.

        Returns
        -------
        tuple[Merchant | None, bool]
            ``(merchant, was_new)``. ``merchant`` is ``None``
            for empty descriptions; ``was_new`` is ``True``
            when this call auto-created a :class:`Merchant`
            (and therefore the caller should set
            ``low_confidence=True`` per decision D2's OR
            semantics). On an alias-table hit, ``was_new`` is
            ``False`` regardless of whether the *merchant*
            was itself a prior auto-create — the
            ``low_confidence`` signal is per-lookup, not
            per-merchant.
        """
        canonical = normalize(description)
        if not canonical:
            # Defensive: a blank or whitespace-only description
            # cannot resolve to a merchant. The caller stamps
            # ``merchant_id=NULL`` and the ``low_confidence``
            # flag is left as-is. The return shape is
            # consistent with the hit path so the caller's
            # branch logic is simpler.
            return None, False  # type: ignore[return-value]

        # Step 1: alias-table hit. Indexed lookup on the
        # ``normalized`` column — the index is created in
        # migration 0006's PR #4 portion.
        alias_result = await session.execute(
            select(MerchantAlias).where(MerchantAlias.normalized == canonical)
        )
        existing_alias = alias_result.scalar_one_or_none()
        if existing_alias is not None:
            # The relationship is ``lazy="joined"`` so the
            # ``Merchant`` is on the attribute without an
            # extra round-trip.
            return existing_alias.merchant, False

        # Step 2: miss — auto-create. Look up the default
        # category by *name* from the closed-set dict the
        # caller already built.
        default_category: Category | None = None
        category_name = KNOWN_MERCHANT_PATTERNS.get(canonical)
        if category_name is not None:
            default_category = categories_by_name.get(category_name.lower())

        merchant = Merchant(
            name=canonical,
            default_category_id=default_category.id if default_category is not None else None,
            is_active=True,
        )
        # Flush caller-owned pending work BEFORE the guarded insert so an
        # unrelated caller flush failure is never mistaken for a race.
        await session.flush()
        try:
            # Insert-scoped savepoint: a lost race rolls back ONLY this
            # candidate insert, leaving earlier caller-owned writes intact.
            async with session.begin_nested():
                session.add(merchant)
                await session.flush()
        except IntegrityError as exc:
            if not _is_target_unique_violation(exc, _MERCHANT_NAME_UNIQUE_KEY):
                raise
            # Re-query the winner; no rollback/commit — the caller owns
            # the outer transaction boundary.
            winner = (
                await session.execute(select(Merchant).where(Merchant.name == canonical))
            ).scalar_one_or_none()
            if winner is None:
                raise
            merchant = winner

        alias = MerchantAlias(
            merchant_id=merchant.id,
            alias_text=description,
            normalized=canonical,
            source=MerchantAliasSource.AUTO,
            confidence=None,
        )
        try:
            # Separate savepoint: a merchant-name conflict can bind a NEW
            # alias to the existing merchant; alias-text recovers alone.
            async with session.begin_nested():
                session.add(alias)
                await session.flush()
        except IntegrityError as exc:
            if not _is_target_unique_violation(exc, _ALIAS_TEXT_UNIQUE_KEY):
                raise
            # The constraint is on the RAW ``alias_text``; re-query by the
            # exact key, not by the non-unique ``normalized``.
            alias_winner = (
                await session.execute(
                    select(MerchantAlias).where(MerchantAlias.alias_text == description)
                )
            ).scalar_one_or_none()
            if alias_winner is None:
                raise
            return alias_winner.merchant, False

        return merchant, True


__all__ = [
    "KNOWN_MERCHANT_PATTERNS",
    "MerchantNormalizer",
    "normalize",
]
