"""Aggregated API v1 router.

Mounts every v1 endpoint module under a single :class:`APIRouter` so
the app factory only needs to include one object. New endpoint
modules should be added here (and only here) when the API surface
grows.

Endpoint modules
----------------

* :mod:`app.api.v1.banks` — read-only bank list (Phase 1, WU 5).
* :mod:`app.api.v1.cards` — card registration and listing.
* :mod:`app.api.v1.categories` — categories list and rename
  (Phase 2, PR #2).
* :mod:`app.api.v1.dashboard` — dashboard KPI / category /
  merchant / monthly / recurring aggregations (Phase 3, PR #9).
* :mod:`app.api.v1.health` — liveness probe.
* :mod:`app.api.v1.merchants` — merchant list and user alias
  binding (Phase 2, PR #4).
* :mod:`app.api.v1.recurring` — recurring-rule list and
  activation toggle (Phase 2, PR #5).
* :mod:`app.api.v1.statements` — statement lookup (Phase 1, WU 4;
  upload removed with JSON-only ingestion).
* :mod:`app.api.v1.transactions` — transaction listing and
  category editing (Phase 1, WU 4).
"""

from fastapi import APIRouter

from app.api.v1.banks import router as banks_router
from app.api.v1.cards import router as cards_router
from app.api.v1.categories import router as categories_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.health import router as health_router
from app.api.v1.merchants import router as merchants_router
from app.api.v1.recurring import router as recurring_router
from app.api.v1.statements import router as statements_router
from app.api.v1.transactions import router as transactions_router

api_v1_router: APIRouter = APIRouter()
# ``health_router`` does not carry an explicit ``APIRouter``
# annotation (the original module relied on a ``# type: ignore``
# on the assignment). The new routers do, so they are
# type-clean; the health ignore is the only one needed.
api_v1_router.include_router(health_router)  # type: ignore[has-type]
api_v1_router.include_router(banks_router)
api_v1_router.include_router(cards_router)
api_v1_router.include_router(categories_router)
api_v1_router.include_router(dashboard_router)
api_v1_router.include_router(merchants_router)
api_v1_router.include_router(recurring_router)
api_v1_router.include_router(statements_router)
api_v1_router.include_router(transactions_router)

__all__ = ["api_v1_router"]
