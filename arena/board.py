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

The forbidden-move test here is a practical one rather than a formal one: fours
and threes are counted per direction, and a three is a direction in which one
more black stone would make an open four.  A formal renju referee also resolves
the case where every continuation of a three runs through a forbidden point of
its own; that recursion is where a full implementation gets large, and this one
stops one level short.  The position is still never lost by accident: an illegal
stone is reported before the board is scored.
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
        if not self.in_bounds(x, y):
            raise IllegalMove(f"({x}, {y}) is outside the board")
        if self.at(x, y) != EMPTY:
            raise IllegalMove(f"({x}, {y}) is already occupied")
        self.cells[y * self.size + x] = color
        self.played += 1

    def empty_positions(self) -> list[tuple[int, int]]:
        return [
            (i % self.size, i // self.size)
            for i, value in enumerate(self.cells)
            if value == EMPTY
        ]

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

    def longest_run(self, x: int, y: int) -> int:
        return max(self.run_length(x, y, dx, dy) for dx, dy in DIRECTIONS)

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
        for dx, dy in DIRECTIONS:
            if self.run_length(x, y, dx, dy) > WIN_LEN:
                return OVERLINE

        fours = threes = 0
        for dx, dy in DIRECTIONS:
            if self._five_points(x, y, dx, dy):
                fours += 1
            elif self._open_four_points(x, y, dx, dy):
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

    def _five_points(self, x: int, y: int, dx: int, dy: int) -> list[tuple[int, int]]:
        """Empty points on this line whose black stone would make exactly five."""
        points = []
        for step, px, py in self._candidates(x, y, dx, dy):
            self.cells[py * self.size + px] = BLACK
            lo, hi = self._span(px, py, dx, dy)
            self.cells[py * self.size + px] = EMPTY
            # The stone at (x, y) sits at step -step from the candidate.
            if hi - lo + 1 == WIN_LEN and lo <= -step <= hi:
                points.append((px, py))
        return points

    def _open_four_points(self, x: int, y: int, dx: int, dy: int) -> list[tuple[int, int]]:
        """Empty points whose black stone would make a four open at both ends."""
        points = []
        for step, px, py in self._candidates(x, y, dx, dy):
            self.cells[py * self.size + px] = BLACK
            lo, hi = self._span(px, py, dx, dy)
            blocked = not (
                self._same(px, py, dx, dy, lo - 1, EMPTY)
                and self._same(px, py, dx, dy, hi + 1, EMPTY)
            )
            self.cells[py * self.size + px] = EMPTY
            if not blocked and hi - lo + 1 == WIN_LEN - 1 and lo <= -step <= hi:
                points.append((px, py))
        return points

    # ------------------------------------------------------------------ misc

    def full(self) -> bool:
        return self.played >= self.size * self.size

    def render(self) -> str:
        """Human-readable snapshot for logs and the local CLI."""
        header = "   " + "".join(f"{x % 10}" for x in range(self.size))
        rows = [header]
        for y in range(self.size):
            line = "".join(
                " ." if self.at(x, y) == EMPTY else (" X" if self.at(x, y) == BLACK else " O")
                for x in range(self.size)
            )
            rows.append(f"{y:2d} {line}")
        return "\n".join(rows)
