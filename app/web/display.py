"""Presentation helpers for text rendered in the web UI.

The demo seed (``app.cli.seed_demo``) records ownership of the rows it
creates so re-running it is idempotent. It does so with an internal
provenance value written into stored text (names) and into structured
JSON (transactions). That value is an implementation detail, so templates
strip it at render time through the filters below. The stored values and
the seed's ownership checks are left untouched.
"""

import re
from collections.abc import MutableMapping
from typing import Any

# Must match ``app.cli.seed_demo.SEED_PROVENANCE``; a test keeps them equal.
DEMO_SEED_PROVENANCE = "finhealth-demo-seed:v1"

_SEED_PROVENANCE_SUFFIX = re.compile(r"\s*\[finhealth-demo-seed:[^\]]*\]\s*$")
_SEED_DESCRIPTION_LABEL = re.compile(r"\s+seed$")


def strip_seed_provenance(value: str) -> str:
    """Remove the bracketed provenance marker appended to a seed-owned name."""
    return _SEED_PROVENANCE_SUFFIX.sub("", value)


def public_description(description: str, raw_json: object) -> str:
    """Drop the trailing ``seed`` label only from rows the demo seed created.

    Ownership comes from the structured ``raw_json`` marker, not from the
    text, so a real statement description that happens to end in "seed" is
    shown unchanged.
    """
    if isinstance(raw_json, dict) and raw_json.get("seed_provenance") == DEMO_SEED_PROVENANCE:
        return _SEED_DESCRIPTION_LABEL.sub("", description)
    return description


def install_public_filters(environment: MutableMapping[str, Any]) -> None:
    """Register the display filters on a Jinja2 environment's ``filters`` mapping."""
    environment["public_name"] = strip_seed_provenance
    environment["public_description"] = public_description
