"""Reference player for the league.

Copy this directory to ``players/<your-github-login>/`` and start editing.
Only the Python 3 standard library is available, the program runs inside a
container with no network, and a fresh process is started for every game.

Protocol recap: read ``start <colour> <size> <free|renju>`` once, then one
``opening`` line listing the stones the referee has already placed (it may be
empty), then loop over opponent moves, writing your own move one line at a time.
``-1 -1`` means you are to move and no move of the opponent's is unseen.

This bot reads the board size from ``start`` but plays the same way on every
board.  Under ``renju`` black must also avoid forbidden moves -- six in a row, a
second four, a second open three -- or lose on the spot; see the referee's rules
and ``players/MasoFod`` for a bot that checks them.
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


def read_opening(colour, mine, theirs):
    """Sort the opening stones into ours and theirs.

    The line is ``opening x1 y1 x2 y2 ...`` in move order and black moves
    first, so stone ``i`` belongs to black when ``i`` is even.  Nothing is sent
    when the referee starts from an empty board.
    """
    parts = read_line()
    if parts is None or not parts or parts[0] != "opening":
        return False
    try:
        numbers = [int(value) for value in parts[1:]]
    except ValueError:
        return False
    for index in range(0, len(numbers) - 1, 2):
        stone = (numbers[index], numbers[index + 1])
        black_stone = (index // 2) % 2 == 0
        if black_stone == (colour == "black"):
            mine.add(stone)
        else:
            theirs.add(stone)
    return True


def main():
    first = read_line()
    if not first or len(first) != 4 or first[0] != "start":
        return
    global SIZE
    try:
        SIZE = int(first[2])
    except ValueError:
        return
    colour = first[1]
    mine, theirs = set(), set()
    if not read_opening(colour, mine, theirs):
        return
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
