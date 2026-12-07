"""MasoFod's player.

Shape-based heuristic.  Every empty point is scored twice: once as if we played
there, once as if the opponent did.  Runs are graded by length *and* by how many
open ends they still have, so a live three outranks a dead three and a live four
outranks everything except an immediate five.

Deterministic: ties break toward the centre, then by scan order, so a match can
be replayed from the same move list.
"""

import sys

SIZE = 15
WIN = 5
CENTRE = (SIZE - 1) // 2
DIRECTIONS = ((1, 0), (0, 1), (1, 1), (1, -1))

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


def best_move(mine, theirs):
    occupied = mine | theirs
    if not occupied:
        return CENTRE, CENTRE

    best = None
    best_score = None
    for x in range(SIZE):
        for y in range(SIZE):
            if (x, y) in occupied:
                continue
            score = score_point(mine, theirs, occupied, x, y)
            if best_score is None or score > best_score:
                best_score = score
                best = (x, y)
    return best


def main():
    first = sys.stdin.readline()
    if not first:
        return
    header = first.split()
    if len(header) != 2 or header[0] != "start":
        return

    mine, theirs = set(), set()
    while True:
        move = read_move()
        if move is None:
            return
        x, y = move
        if x >= 0:
            theirs.add((x, y))

        chosen = best_move(mine, theirs)
        if chosen is None:
            return
        mine.add(chosen)
        sys.stdout.write(str(chosen[0]) + " " + str(chosen[1]) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
