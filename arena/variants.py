"""The boards this league plays on.

A player takes part in a variant by shipping its entry file:
``main.py`` (15x15), ``big.py`` (20x20), ``renju.py`` (15x15 renju) and
``big_renju.py`` (20x20 renju).  All four are optional; a directory with a
single entry file still plays.

Ratings are kept per variant, because they answer different questions: a good
15x15 player is not automatically a good 20x20 player, and a renju player has
to know the restrictions black plays under.  The match payload carries the
variant key, which is what the server keys its rating pools on.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Variant:
    key: str
    size: int
    renju: bool

    @property
    def entry(self) -> str:
        """Repository-relative file name a player ships for this variant."""
        return f"{self.key}.py"

    @property
    def label(self) -> str:
        return f"{self.size}x{self.size} " + ("renju" if self.renju else "free-style")


VARIANTS: dict[str, Variant] = {
    variant.key: variant
    for variant in (
        Variant("main", 15, False),
        Variant("big", 20, False),
        Variant("renju", 15, True),
        Variant("big_renju", 20, True),
    )
}

DEFAULT_VARIANT = "main"
ENTRIES = tuple(variant.entry for variant in VARIANTS.values())


def get(key: str) -> Variant:
    try:
        return VARIANTS[key]
    except KeyError:
        raise ValueError(
            f"unknown variant {key!r}; choose from {', '.join(VARIANTS)}"
        ) from None


def by_entry(filename: str) -> Variant | None:
    """The variant an entry file name belongs to, or None for any other file."""
    lowered = filename.lower()
    for variant in VARIANTS.values():
        if variant.entry.lower() == lowered:
            return variant
    return None
