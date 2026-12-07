"""MasoFod's player, on whichever board the referee announces.

Shape-based heuristic.  Every empty point is scored twice: once as if we played
there, once as if the opponent did.  Runs are graded by length *and* by how many
open ends they still have, so a live three outranks a dead three and a live four
outranks everything except an immediate five.

Board size and rule set arrive in the ``start`` line, so this one program plays
15x15 and 20x20, free-style and renju.  Under renju, black first checks that a
candidate is not a forbidden move -- six in a row, a second four or a second
open three -- with the same definitions the referee applies.

Deterministic: ties break toward the centre, then by scan order, so a match can
be replayed from the same move list.
"""

import sys

SIZE = 15
RENJU = False
CENTRE = 7
WIN = 5
DIRECTIONS = ((1, 0), (0, 1), (1, 1), (1, -1))
# How many of the best points are tested against the renju restrictions before
# the program settles for one anyway.  A player with no legal move in its top
# handful is losing the game regardless of which stone it picks.
RENJU_CHECKS = 24

FIVE = 1_000_000
OPEN_FOUR = 50_000
CLOSED_FOUR = 10_000
OPEN_THREE = 5_000
CLOSED_THREE = 500
OPEN_TWO = 100
CLOSED_TWO = 10

# Slightly favouring our own shapes breaks the symmetry of mirror openings.
ATTACK_WEIGHT = 1.15


def read_move():
    line = sys.stdin.readline()
    if not line:
        return None
    parts = line.split()
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def read_opening(colour, mine, theirs):
    """Collect the stones the referee placed, split by side.

    ``opening x1 y1 x2 y2 ...`` is a prefix of the game in move order and black
    moves first, so stone ``i`` is black when ``i`` is even.
    """
    line = sys.stdin.readline()
    if not line:
        return False
    parts = line.split()
    if not parts or parts[0] != "opening":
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


def in_bounds(x, y):
    return 0 <= x < SIZE and 0 <= y < SIZE


def line_value(run, open_ends):
    if run >= WIN:
        return FIVE
    if run == 4:
        return OPEN_FOUR if open_ends == 2 else CLOSED_FOUR
    if run == 3:
        return OPEN_THREE if open_ends == 2 else CLOSED_THREE
    if run == 2:
        return OPEN_TWO if open_ends == 2 else CLOSED_TWO
    return 1


def shape_score(stones, occupied, x, y, dx, dy):
    """Value of the line through (x, y) if a stone of ``stones`` were there."""
    run = 1
    open_ends = 0
    for sign in (1, -1):
        cx, cy = x + dx * sign, y + dy * sign
        while in_bounds(cx, cy) and (cx, cy) in stones:
            run += 1
            cx += dx * sign
            cy += dy * sign
        if in_bounds(cx, cy) and (cx, cy) not in occupied:
            open_ends += 1
    return line_value(run, open_ends)


def score_point(mine, theirs, occupied, x, y):
    attack = 0
    defence = 0
    for dx, dy in DIRECTIONS:
        attack += shape_score(mine, occupied, x, y, dx, dy)
        defence += shape_score(theirs, occupied, x, y, dx, dy)
    # The centre bonus never outweighs a real shape; it only settles ties.
    centre = CENTRE - (abs(x - CENTRE) + abs(y - CENTRE)) // 2
    return attack * ATTACK_WEIGHT + defence + centre


def span(stones, x, y, dx, dy):
    """Inclusive step range ``[lo, hi]`` of the run of ``stones`` through (x, y)."""
    lo = 0
    while in_bounds(x + dx * (lo - 1), y + dy * (lo - 1)) and (
        x + dx * (lo - 1),
        y + dy * (lo - 1),
    ) in stones:
        lo -= 1
    hi = 0
    while in_bounds(x + dx * (hi + 1), y + dy * (hi + 1)) and (
        x + dx * (hi + 1),
        y + dy * (hi + 1),
    ) in stones:
        hi += 1
    return lo, hi


def neighbours(x, y, dx, dy):
    for step in range(-(WIN - 1), WIN):
        if step == 0:
            continue
        px, py = x + dx * step, y + dy * step
        if in_bounds(px, py):
            yield step, px, py


def completion_points(stones, occupied, x, y, dx, dy):
    """Empty points nearby whose stone would make exactly five through (x, y)."""
    found = []
    for step, px, py in neighbours(x, y, dx, dy):
        if (px, py) in occupied:
            continue
        lo, hi = span(stones | {(px, py)}, px, py, dx, dy)
        if hi - lo + 1 == WIN and lo <= -step <= hi:
            found.append((px, py))
    return found


def open_four_points(stones, occupied, x, y, dx, dy):
    """Empty points nearby whose stone would make a four open at both ends."""
    found = []
    for step, px, py in neighbours(x, y, dx, dy):
        if (px, py) in occupied:
            continue
        lo, hi = span(stones | {(px, py)}, px, py, dx, dy)
        if hi - lo + 1 != WIN - 1 or not lo <= -step <= hi:
            continue
        ends = (
            (px + dx * (lo - 1), py + dy * (lo - 1)),
            (px + dx * (hi + 1), py + dy * (hi + 1)),
        )
        if all(in_bounds(ex, ey) and (ex, ey) not in occupied for ex, ey in ends):
            found.append((px, py))
    return found


def is_forbidden(mine, theirs, x, y):
    """Would this black stone break a renju restriction?"""
    trial = mine | {(x, y)}
    occupied = trial | theirs
    for dx, dy in DIRECTIONS:
        lo, hi = span(trial, x, y, dx, dy)
        if hi - lo + 1 > WIN:
            return True
    fours = threes = 0
    for dx, dy in DIRECTIONS:
        if completion_points(trial, occupied, x, y, dx, dy):
            fours += 1
        elif open_four_points(trial, occupied, x, y, dx, dy):
            threes += 1
    return fours >= 2 or threes >= 2


def best_move(mine, theirs, guard):
    occupied = mine | theirs
    if not occupied:
        return CENTRE, CENTRE

    ranked = []
    for x in range(SIZE):
        for y in range(SIZE):
            if (x, y) in occupied:
                continue
            ranked.append((score_point(mine, theirs, occupied, x, y), (x, y)))
    if not ranked:
        return None
    # Stable sort: equal scores keep scan order, which is what makes the program
    # deterministic.  The centre is already folded into the score.
    ranked.sort(key=lambda item: -item[0])

    for _, (x, y) in ranked[:RENJU_CHECKS]:
        if guard and is_forbidden(mine, theirs, x, y):
            continue
        return x, y
    return ranked[0][1]


def main():
    first = sys.stdin.readline()
    if not first:
        return
    header = first.split()
    if len(header) != 4 or header[0] != "start":
        return

    colour, size, rule = header[1], header[2], header[3]
    global SIZE, RENJU, CENTRE
    try:
        SIZE = int(size)
    except ValueError:
        return
    RENJU = rule == "renju"
    CENTRE = (SIZE - 1) // 2
    guard = RENJU and colour == "black"

    mine, theirs = set(), set()
    if not read_opening(colour, mine, theirs):
        return
    while True:
        move = read_move()
        if move is None:
            return
        x, y = move
        if x >= 0:
            theirs.add((x, y))

        chosen = best_move(mine, theirs, guard)
        if chosen is None:
            return
        mine.add(chosen)
        sys.stdout.write(str(chosen[0]) + " " + str(chosen[1]) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
