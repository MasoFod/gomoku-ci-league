"""Reference player for the league.

Copy this directory to ``players/<your-github-login>/`` and start editing.
Only the Python 3 standard library is available, the program runs inside a
container with no network, and a fresh process is started for every game.

Protocol recap: read ``start <colour>`` once, then loop over opponent moves,
writing your own move one line at a time.  ``-1 -1`` means the board is empty
and you move first.
"""

import sys

SIZE = 15
DIRECTIONS = ((1, 0), (0, 1), (1, 1), (1, -1))
WIN = 5


def read_line():
    line = sys.stdin.readline()
    if not line:
        return None
    return line.split()


def run_length(occupied, x, y, dx, dy):
    """How many stones of ``occupied`` sit on the ray through (x, y)."""
    total = 0
    for sign in (1, -1):
        cx, cy = x + dx * sign, y + dy * sign
        while 0 <= cx < SIZE and 0 <= cy < SIZE and (cx, cy) in occupied:
            total += 1
            cx += dx * sign
            cy += dy * sign
    return total


def best_move(mine, theirs):
    empty = [
        (x, y)
        for x in range(SIZE)
        for y in range(SIZE)
        if (x, y) not in mine and (x, y) not in theirs
    ]
    if not empty:
        return None
    if not mine and not theirs:
        return (SIZE // 2, SIZE // 2)

    def attack(x, y):
        return sum(run_length(mine, x, y, dx, dy) for dx, dy in DIRECTIONS)

    def defend(x, y):
        return sum(run_length(theirs, x, y, dx, dy) for dx, dy in DIRECTIONS)

    # 1. finish the game now, 2. block an immediate loss, 3. otherwise grow.
    for x, y in empty:
        if any(run_length(mine, x, y, dx, dy) + 1 >= WIN for dx, dy in DIRECTIONS):
            return (x, y)
    for x, y in empty:
        if any(run_length(theirs, x, y, dx, dy) + 1 >= WIN for dx, dy in DIRECTIONS):
            return (x, y)
    return max(empty, key=lambda p: attack(*p) * 2 + defend(*p))


def main():
    first = read_line()
    if not first or first[0] != "start":
        return
    mine, theirs = set(), set()
    while True:
        parts = read_line()
        if parts is None:
            return
        try:
            x, y = int(parts[0]), int(parts[1])
        except (IndexError, ValueError):
            return
        if x >= 0:
            theirs.add((x, y))
        move = best_move(mine, theirs)
        if move is None:
            return
        mine.add(move)
        sys.stdout.write(f"{move[0]} {move[1]}\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
