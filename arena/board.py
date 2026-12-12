"""A gomoku board, free-style or renju, on a 15x15 or 20x20 grid.

Coordinates are 0-indexed ``(x, y)`` with the origin at the top-left corner.
Black moves first.  A full board with no winner is a draw.

In free-style play five *or more* in a row wins, for either colour.

With ``renju`` on, black is bound by the renju restrictions.  A black stone that
makes six or more in a row, that completes a second four, or that makes a second
open three is a forbidden move: black loses at once.  A five that black makes
wins even when the same stone would be forbidden in another direction — the win
is judged first.  White has no restrictions and wins with five or more, an
overline included.

The forbidden-move test is the formal one.

* A **four** is a row of four stones that one more black stone would complete to
  exactly five.  Fours are counted by their stones, not by their completing
  points: the two ends of an open four complete the same row and are one four,
  while ``X_XXX_X`` holds two different rows and is a double four on a single
  line.  A four never needs to be questioned further, because the stone that
  completes it makes five, and a five is never forbidden.
* A **three** is a row that one more black stone would turn into an open four
  *and that stone is itself legal*.  If every continuation of the three runs
  through a point that would be forbidden for black, the three is not a three
  and does not count towards a double three.  Deciding that is recursive — the
  extension point has its own fours and threes — and it terminates because each
  level places one more stone.  ``MAX_FORBIDDEN_DEPTH`` is a guard against a
  pathological position, not a rule.
"""

from __future__ import annotations

SIZE = 15
WIN_LEN = 5
CELL_COUNT = SIZE * SIZE

EMPTY = 0
BLACK = 1
WHITE = 2

COLOR_NAMES = {BLACK: "black", WHITE: "white"}

DIRECTIONS = ((1, 0), (0, 1), (1, 1), (1, -1))

# What ``Board.forbidden`` reports.  The referee turns these into verdicts.
OVERLINE = "overline"
DOUBLE_FOUR = "double_four"
DOUBLE_THREE = "double_three"

# Deciding whether a three is real asks whether its extension point is legal, and
# that question recurses.  Each level places one more stone, so the depth is
# bounded by the empty cells and a real position never comes close to this; the
# cap only stops a pathological one from spinning.
MAX_FORBIDDEN_DEPTH = 16


def opponent(color: int) -> int:
    return WHITE if color == BLACK else BLACK


class IllegalMove(Exception):
    """Raised when a move cannot be applied to the board."""


class Board:
    __slots__ = ("size", "renju", "cells", "played")

    def __init__(self, size: int = SIZE, renju: bool = False) -> None:
        self.size = size
        self.renju = renju
        self.cells: list[int] = [EMPTY] * (size * size)
        self.played: int = 0

    def at(self, x: int, y: int) -> int:
        return self.cells[y * self.size + x]

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.size and 0 <= y < self.size

    def is_legal(self, x: int, y: int) -> bool:
        return self.in_bounds(x, y) and self.at(x, y) == EMPTY

    def place(self, x: int, y: int, color: int) -> None:
        if color not in COLOR_NAMES:
            raise IllegalMove(f"{color!r} is not a stone colour")
        if not self.in_bounds(x, y):
            raise IllegalMove(f"({x}, {y}) is outside the board")
        if self.at(x, y) != EMPTY:
            raise IllegalMove(f"({x}, {y}) is already occupied")
        self.cells[y * self.size + x] = color
        self.played += 1

    # ------------------------------------------------------------- line scans

    def run_length(self, x: int, y: int, dx: int, dy: int) -> int:
        """How many stones of the colour at (x, y) sit on the ray through it."""
        color = self.at(x, y)
        if color == EMPTY:
            return 0
        total = 1
        for sign in (1, -1):
            cx, cy = x + dx * sign, y + dy * sign
            while self.in_bounds(cx, cy) and self.at(cx, cy) == color:
                total += 1
                cx += dx * sign
                cy += dy * sign
        return total

    def wins(self, x: int, y: int) -> bool:
        """True when the stone at (x, y) completes a winning run."""
        color = self.at(x, y)
        if color == EMPTY:
            return False
        runs = [self.run_length(x, y, dx, dy) for dx, dy in DIRECTIONS]
        if self.renju and color == BLACK:
            # For black only an exact five wins, and it wins even when the same
            # stone makes an overline in another direction.  Six in a row on its
            # own is caught by ``forbidden`` right after this check.
            return WIN_LEN in runs
        return max(runs) >= WIN_LEN

    # ------------------------------------------------------------- renju rules

    def forbidden(self, x: int, y: int) -> str | None:
        """Why black's stone at (x, y) is forbidden, or None when it is legal.

        Only ever reports for black on a renju board; white is unrestricted.
        """
        if not self.renju or self.at(x, y) != BLACK:
            return None
        return self._forbidden(x, y, {}, 0)

    def _forbidden(
        self, x: int, y: int, memo: dict, depth: int
    ) -> str | None:
        """``forbidden`` with a memo, so the recursion stays affordable.

        The key is the whole board because a probe places a stone before asking:
        two questions with the same stones and the same point always have the
        same answer.
        """
        key = (bytes(self.cells), x, y)
        if key in memo:
            return memo[key]
        verdict = self._judge(x, y, memo, depth)
        memo[key] = verdict
        return verdict

    def _judge(self, x: int, y: int, memo: dict, depth: int) -> str | None:
        runs = [self.run_length(x, y, dx, dy) for dx, dy in DIRECTIONS]
        # A five wins, even when the same stone is forbidden in another
        # direction, so it is never a forbidden move.
        if WIN_LEN in runs:
            return None
        if max(runs) > WIN_LEN:
            return OVERLINE

        fours = threes = 0
        for dx, dy in DIRECTIONS:
            rows = self._four_rows(x, y, dx, dy)
            if rows:
                fours += len(rows)
            elif self._open_four_points(x, y, dx, dy, memo, depth):
                threes += 1
        if fours >= 2:
            return DOUBLE_FOUR
        if threes >= 2:
            return DOUBLE_THREE
        return None

    def _cell(self, x: int, y: int, dx: int, dy: int, step: int) -> tuple[int, int]:
        return x + dx * step, y + dy * step

    def _same(self, x: int, y: int, dx: int, dy: int, step: int, color: int) -> bool:
        cx, cy = self._cell(x, y, dx, dy, step)
        return self.in_bounds(cx, cy) and self.at(cx, cy) == color

    def _span(self, x: int, y: int, dx: int, dy: int) -> tuple[int, int]:
        """Inclusive step range ``[lo, hi]`` of the run through (x, y)."""
        color = self.at(x, y)
        lo = 0
        while self._same(x, y, dx, dy, lo - 1, color):
            lo -= 1
        hi = 0
        while self._same(x, y, dx, dy, hi + 1, color):
            hi += 1
        return lo, hi

    def _candidates(self, x: int, y: int, dx: int, dy: int):
        """Empty points near (x, y) that could still join its line."""
        for step in range(-(WIN_LEN - 1), WIN_LEN):
            if step == 0:
                continue
            px, py = self._cell(x, y, dx, dy, step)
            if self.in_bounds(px, py) and self.at(px, py) == EMPTY:
                yield step, px, py

    def _with_stone(self, x: int, y: int, probe):
        """Run ``probe`` with a temporary black stone at (x, y), then restore.

        The stone is put back in a ``finally`` so that an exception raised by the
        probe cannot leave a ghost stone on the board: every later verdict is
        computed from ``cells`` and would inherit it.
        """
        index = y * self.size + x
        self.cells[index] = BLACK
        try:
            return probe()
        finally:
            self.cells[index] = EMPTY

    def _four_rows(self, x: int, y: int, dx: int, dy: int) -> list[frozenset]:
        """The distinct rows of four that one more black stone would complete.

        A row is identified by its four stones, not by its completing point: the
        two ends of an open four complete the same four stones and are one four,
        while ``X_XXX_X`` holds two different rows and is a double four even
        though both sit on one line.
        """
        rows: list[frozenset] = []
        for step, px, py in self._candidates(x, y, dx, dy):
            lo, hi = self._with_stone(px, py, lambda: self._span(px, py, dx, dy))
            # The stone at (x, y) sits at -step from the candidate, so a run that
            # misses it did not create a four through this move.
            if hi - lo + 1 != WIN_LEN or not (lo <= -step <= hi):
                continue
            stones = frozenset(
                (px + dx * k, py + dy * k) for k in range(lo, hi + 1) if k != 0
            )
            if stones not in rows:
                rows.append(stones)
        return rows

    def _open_four_points(
        self, x: int, y: int, dx: int, dy: int, memo: dict, depth: int
    ) -> list[tuple[int, int]]:
        """Empty points whose black stone would make a *legal* four open at both ends.

        The legality filter is the whole difference between this and the one-level
        test it replaces: a point that would itself be a double three, a double
        four or an overline cannot be the move that turns a three into an open
        four, so the three is not a three.  Asking ``_forbidden`` about that point
        is what recurses, and the memo keeps the repeated questions cheap.
        """
        points = []
        for step, px, py in self._candidates(x, y, dx, dy):
            lo, hi = self._with_stone(px, py, lambda: self._span(px, py, dx, dy))
            if hi - lo + 1 != WIN_LEN - 1 or not (lo <= -step <= hi):
                continue
            if not (
                self._same(px, py, dx, dy, lo - 1, EMPTY)
                and self._same(px, py, dx, dy, hi + 1, EMPTY)
            ):
                continue
            if depth < MAX_FORBIDDEN_DEPTH and self._with_stone(
                px, py, lambda: self._forbidden(px, py, memo, depth + 1)
            ) is not None:
                continue
            points.append((px, py))
        return points

    # ------------------------------------------------------------------ misc

    def full(self) -> bool:
        return self.played >= self.size * self.size
