"""Read the rating snapshot the league server publishes.

The server writes ``ratings.json`` to a ``data`` branch after every scored
match; the workflows fetch that branch and hand the file here.  Reading a local
file removes the only reason the runner ever had to call the public API, where a
CDN answered the default urllib signature with 403, which quietly degraded
the opponent draw.

The file looks like this::

    {"schema": 1,
     "updated_at": "2026-12-11T08:04:00+00:00",
     "variants": {"main": {"alice": {"rating": 1512.4, "games": 10}}}}

Logins keep the case GitHub reports, because a roster entry becomes a directory
name (``players/<login>/main.py``) and the draw match is case-insensitive
anyway.  The snapshot is a *cache*: everything here degrades to "no ratings"
rather than raising, so a stale or hand-edited file costs the draw its shape and
nothing else.
"""

from __future__ import annotations

import json
from pathlib import Path

SNAPSHOT_SCHEMA = 1


def read(path: Path) -> dict:
    """Load a snapshot file, rejecting anything that is not one.

    The ``schema`` field is checked rather than ignored: a server that starts
    writing a newer layout must degrade this reader to "no ratings" instead of
    having the old parser silently misread the new file.  ``bool`` is refused as
    a number because ``isinstance(True, int)`` would otherwise let ``games:
    true`` rank as one game.
    """
    payload = json.loads(Path(path).read_text("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("a snapshot must be a JSON object")
    schema = payload.get("schema")
    if schema != SNAPSHOT_SCHEMA:
        raise ValueError(
            f"snapshot schema is {schema!r}, this reader understands {SNAPSHOT_SCHEMA}"
        )
    variants = payload.get("variants")
    if not isinstance(variants, dict):
        raise ValueError("a snapshot must carry a 'variants' object")
    return payload


def rows(payload: dict, variant_key: str) -> list[tuple[str, float, int]]:
    """``(login, rating, games)`` for one ladder, skipping malformed entries."""
    table = (payload.get("variants") or {}).get(variant_key) or {}
    if not isinstance(table, dict):
        return []
    parsed: list[tuple[str, float, int]] = []
    for login, entry in table.items():
        if not isinstance(login, str) or not isinstance(entry, dict):
            continue
        rating = entry.get("rating")
        games = entry.get("games", 0)
        if _is_number(rating) and _is_number(games) and not isinstance(games, bool):
            parsed.append((login, float(rating), int(games)))
    return parsed


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def ratings(payload: dict, variant_key: str) -> dict[str, float]:
    """Lower-cased login -> rating, the shape ``arena.daily`` draws against."""
    return {login.lower(): rating for login, rating, _ in rows(payload, variant_key)}


def top_rated(payload: dict, variant_key: str, limit: int) -> list[str]:
    """Mirror of ``GET /api/rankings``: rating descending, then games.

    The login tie-break is added so two players on the same score in the same
    number of games always produce the same roster; the API leaves that order to
    SQLite.
    """
    table = sorted(
        rows(payload, variant_key), key=lambda row: (-row[1], -row[2], row[0].lower())
    )
    return [login for login, _, _ in table[:limit]]


def thinnest(payload: dict, variant_key: str, limit: int) -> list[str]:
    """Mirror of ``GET /api/playoff``: fewest games first, then the lower rating."""
    table = sorted(
        rows(payload, variant_key), key=lambda row: (row[2], row[1], row[0].lower())
    )
    return [login for login, _, _ in table[:limit]]
