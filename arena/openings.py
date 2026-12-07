"""Openings: the stones the referee places before either side decides anything.

Two deterministic programs replaying each other produce the same game every
time, so a ten-game series used to be two boards repeated five times and carried
the information of a single game.  Every game now starts from a short opening
that is *drawn*, not chosen: the players are asked to play a position instead of
inventing one.

An opening is a prefix of a game — stones in move order, black first, always of
even length so that black makes the first free move.  Consecutive games of a
series share one opening while the sides swap, so whatever edge a position
carries is handed to both players and only skill decides the pair.  The price of
an unbalanced position is therefore paid in signal, not in fairness.

The referee draws at play time rather than deriving the opening from the pull
request number: the opponent is drawn deterministically from public data, so a
challenger that knew the position in advance could precompute a win against that
opponent's published source.  The drawn stones are recorded in the result, so a
finished game remains reproducible after the fact.
"""

from __future__ import annotations

import random

from arena.board import BLACK, WHITE, Board, IllegalMove

Opening = tuple[tuple[int, int], ...]

# Six standard starts, written as offsets from the centre so that the same book
# serves every board size.  Every one stays within two points of the middle, and
# none leaves either side owning a three, so no position here is decided before
# the first free move.  The last is a unit square: a quarter turn about its
# middle maps black's two stones onto white's, which makes that position exactly
# colour-symmetric by construction rather than by judgement.
BOOK: tuple[Opening, ...] = (
    ((0, 0), (1, 0)),  # 直: white answers on the same line
    ((0, 0), (1, 1)),  # 斜: white answers on the diagonal
    ((0, 0), (2, 0)),  # 长: white answers two points away
    ((0, 0), (2, 1)),  # 桂: white answers at a knight's distance
    ((0, 0), (1, 1), (-1, -1), (1, -1)),
    ((0, 0), (0, 1), (1, 1), (1, 0)),
)


def centre(size: int) -> tuple[int, int]:
    """The point every opening in the book is written around."""
    return (size - 1) // 2, (size - 1) // 2


def place(size: int, offsets: Opening) -> Opening:
    """Turn a book entry into absolute coordinates on a ``size`` board."""
    cx, cy = centre(size)
    return tuple((cx + dx, cy + dy) for dx, dy in offsets)


def validate(opening: Opening, size: int) -> None:
    """Reject an opening the referee could not place on a fresh board.

    Called for every game rather than once at import: the book is plain data and
    a future entry may be added by someone who never read this file.
    """
    if len(opening) % 2:
        raise ValueError(
            "an opening must hold an even number of stones, so that black is to "
            f"move once it is placed; got {len(opening)}"
        )
    board = Board(size)
    for index, (x, y) in enumerate(opening):
        color = BLACK if index % 2 == 0 else WHITE
        try:
            board.place(x, y, color)
        except IllegalMove as exc:
            raise ValueError(f"opening stone {index + 1} at ({x}, {y}): {exc}") from exc
        if board.wins(x, y):
            raise ValueError(
                f"opening stone {index + 1} at ({x}, {y}) already completes five in a row"
            )


def plan(count: int, size: int, rng: random.Random | None = None) -> list[Opening]:
    """Return one opening per game, two consecutive games per opening.

    Games 2k and 2k+1 get the same position while the players swap colours, so
    each opening is faced once from each side.  An odd ``count`` leaves the last
    game unpaired, which is the caller's business: a single game has no partner
    to cancel against.

    ``rng`` defaults to :class:`random.SystemRandom` so that the position is not
    predictable from anything the challenger can read before the match runs.
    """
    if count <= 0:
        return []
    chooser = rng if rng is not None else random.SystemRandom()
    drawn: list[Opening] = []
    while len(drawn) < count:
        opening = place(size, chooser.choice(BOOK))
        drawn.append(opening)
        drawn.append(opening)
    return drawn[:count]
