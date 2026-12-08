"""Elo rating updates, one game at a time.

Every decisive game is worth K points; a draw is worth half to each side.  The
league uses a single pool with K=16 and a 1500 starting rating.
"""

from __future__ import annotations

DEFAULT_RATING = 1500.0
K_FACTOR = 16.0


def expected_score(rating: float, opponent_rating: float) -> float:
    """Probability that ``rating`` beats ``opponent_rating``."""
    return 1.0 / (1.0 + 10.0 ** ((opponent_rating - rating) / 400.0))


def apply_game(
    rating: float, opponent_rating: float, score: float, k: float = K_FACTOR
) -> tuple[float, float]:
    """Return (new_rating, delta) after one game scored 1.0 / 0.5 / 0.0."""
    delta = k * (score - expected_score(rating, opponent_rating))
    return rating + delta, delta


def apply_series(
    rating_a: float, rating_b: float, scores_a: list[float], k: float = K_FACTOR
) -> tuple[float, float, list[tuple[float, float]]]:
    """Fold a series of games into two ratings.

    Returns the final ratings plus the per-game deltas so the server can keep an
    audit trail of every rating change.
    """
    deltas: list[tuple[float, float]] = []
    for score in scores_a:
        # Both deltas are derived from the ratings at the start of the game,
        # which keeps every game zero-sum.
        delta_a = k * (score - expected_score(rating_a, rating_b))
        delta_b = -delta_a
        rating_a += delta_a
        rating_b += delta_b
        deltas.append((delta_a, delta_b))
    return rating_a, rating_b, deltas
