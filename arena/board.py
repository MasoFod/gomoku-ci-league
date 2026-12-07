"""15x15 gomoku board.

Coordinates are 0-indexed ``(x, y)`` with the origin at the top-left corner.
Black moves first.  Five *or more* in a row wins; there is no forbidden-move
(renju) rule, so overlines are also winning.  A full board with no winner is a
draw.
"""

from __future__ import annotations

SIZE = 15
WIN_LEN = 5
CELL_COUNT = SIZE * SIZE

EMPTY = 0
BLACK = 1
WHITE = 2

COLOR_NAMES = {BLACK: "black", WHITE: "white"}


def opponent(color: int) -> int:
    return WHITE if color == BLACK else BLACK


class IllegalMove(Exception):
    """Raised when a move cannot be applied to the board."""


class Board:
    __slots__ = ("cells", "played")

    def __init__(self) -> None:
        self.cells: list[int] = [EMPTY] * CELL_COUNT
        self.played: int = 0

    def at(self, x: int, y: int) -> int:
        return self.cells[y * SIZE + x]

    @staticmethod
    def in_bounds(x: int, y: int) -> bool:
        return 0 <= x < SIZE and 0 <= y < SIZE

    def is_legal(self, x: int, y: int) -> bool:
        return self.in_bounds(x, y) and self.at(x, y) == EMPTY

    def place(self, x: int, y: int, color: int) -> None:
        if not self.in_bounds(x, y):
            raise IllegalMove(f"({x}, {y}) is outside the board")
        if self.at(x, y) != EMPTY:
            raise IllegalMove(f"({x}, {y}) is already occupied")
        self.cells[y * SIZE + x] = color
        self.played += 1

    def empty_positions(self) -> list[tuple[int, int]]:
        return [(i % SIZE, i // SIZE) for i, v in enumerate(self.cells) if v == EMPTY]

    def wins(self, x: int, y: int) -> bool:
        """True when the stone at (x, y) completes a run of WIN_LEN or more."""
        color = self.at(x, y)
        if color == EMPTY:
            return False
        for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1)):
            run = 1
            for sign in (1, -1):
                cx, cy = x + dx * sign, y + dy * sign
                while self.in_bounds(cx, cy) and self.at(cx, cy) == color:
                    run += 1
                    cx += dx * sign
                    cy += dy * sign
            if run >= WIN_LEN:
                return True
        return False

    def full(self) -> bool:
        return self.played >= CELL_COUNT

    def render(self) -> str:
        """Human-readable snapshot for logs and the local CLI."""
        header = "   " + "".join(f"{x % 10}" for x in range(SIZE))
        rows = [header]
        for y in range(SIZE):
            line = "".join(
                " ." if self.at(x, y) == EMPTY else (" X" if self.at(x, y) == BLACK else " O")
                for x in range(SIZE)
            )
            rows.append(f"{y:2d} {line}")
        return "\n".join(rows)
