"""Display-only helpers for user-facing names in the web layer."""

import pytest

from app.cli import seed_demo
from app.web.display import strip_seed_provenance


def test_strip_seed_provenance_removes_demo_marker_from_seeded_name() -> None:
    """Seed ownership markers stay in the database but never reach the rendered UI."""
    seeded_name = seed_demo._marked_text("Netflix", "merchant/netflix")

    assert seed_demo.SEED_PROVENANCE in seeded_name
    assert strip_seed_provenance(seeded_name) == "Netflix"


@pytest.mark.parametrize("name", ["Santander Chile", "Groceries", "Dining Out"])
def test_strip_seed_provenance_leaves_user_names_unchanged(name: str) -> None:
    """Names without a seed marker are rendered exactly as stored."""
    assert strip_seed_provenance(name) == name


from app.web.display import DEMO_SEED_PROVENANCE, public_description  # noqa: E402


def test_display_provenance_constant_matches_seed_producer() -> None:
    """The display rule and the seed writer must agree on the provenance value."""
    assert DEMO_SEED_PROVENANCE == seed_demo.SEED_PROVENANCE


def test_public_description_drops_the_demo_seed_label_only_for_seed_owned_rows() -> None:
    """A seed-owned row loses its trailing ' seed' label; a real description keeps the word."""
    seeded = {"seed_provenance": seed_demo.SEED_PROVENANCE, "stable_key": "transaction/x"}

    assert public_description("jumbo Groceries seed", seeded) == "jumbo Groceries"
    assert public_description("Compra seed", None) == "Compra seed"
    assert public_description("Pago seed", {"source": "statement"}) == "Pago seed"
