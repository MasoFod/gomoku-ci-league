"""MasoFod's player, on whichever board the referee announces.

Search-based heuristic.  Every empty point near a stone is ordered by the shapes
the move would build for us and for the opponent, then a depth-limited negamax
with alpha-beta pruning plays the top handful of those points.  The referee's
win rule -- and, under renju, the forbidden-move rule -- is applied inside the
search, so a win in two, the right block, and a double threat are found rather
than guessed from a single static score.

Board size and rule set arrive in the ``start`` line, so this one program plays
15x15 and 20x20, free-style and renju.  Under renju, black candidates are
filtered with the same forbidden test the referee applies: six in a row, a
second four, or a second open three.  A stone that makes exactly five wins even
when it would be forbidden in another direction, which is why the five check is
made before the overline and double-threat counts.

The test is the formal one, recursion included: a three only counts when the
stone that would lengthen it into an open four is itself legal, so a false three
whose continuation is a double three or a double four counts for nothing.  Fours
are counted by their stones, which catches a double four on a single line
(``X_XXX_X``) while leaving an open four as one four.

Candidate order is fixed and ties break toward the centre and then by scan order.
The search deepens one ply at a time under a conservative per-move clock, so a
loaded host plays the deepest move it can finish instead of losing on time; a
position that fits comfortably in that budget is searched to the same depth every
time, which keeps a replayed game faithful in practice.
"""

import sys
import time

SIZE = 15
RENJU = False
CENTRE = 7
WIN = 5
BLACK = 1
WHITE = 2
DIRECTIONS = ((1, 0), (0, 1), (1, 1), (1, -1))

# Shape weights used to order candidate moves.
FIVE = 1_000_000
OPEN_FOUR = 50_000
CLOSED_FOUR = 10_000
OPEN_THREE = 5_000
CLOSED_THREE = 500
OPEN_TWO = 100
CLOSED_TWO = 10

# How much a shape of ours is worth relative to the same shape for the
# opponent.  Slightly above one breaks the symmetry of mirror openings.
ATTACK_WEIGHT = 1.15

# Leaf evaluation scans every five-cell window on the board and scores it by how
# many stones one colour has there; a window holding both colours scores zero.
WINDOW_SCORE = (0, 1, 12, 120, 1_200, 120_000)
WIN_SCORE = 10_000_000

# Top-K candidate moves at each ply of the search, and the deepest ply the
# iterative deepening will try.  The 20x20 board has far more points around each
# stone, so it gets one ply less.
SEARCH_BRANCH = (14, 10, 8, 6, 6)
SEARCH_DEPTH = 6
BIG_DEPTH = 5
RADIUS = 2

# Renju only.  Deciding whether a three is real asks whether the stone that would
# lengthen it into an open four is itself legal, and that question recurses.  Each
# level places one more stone, so a real position never comes close to this cap;
# it only stops a pathological one from spinning.  Matches the referee.
MAX_FORBIDDEN_DEPTH = 16

# Clock.  The referee gives each side a 30 s bank for its own moves, and a single
# move must answer within 1 s.  The bot keeps its own running total, stays a few
# seconds short of the bank, and spends at most ``MOVE_BUDGET`` on a move; the
# share of what is left shrinks automatically if a game runs long.
MOVE_BUDGET = 0.8
BANK_GUARD = 26.5
SPENT = 0.0
DEADLINE = 0.0

# Board state, set up by ``prepare`` once the referee announces the variant.
CELLS = []
NCOUNT = []
NEAR = []
CELL_LINES = []
LINE_WINDOWS = []
LINE_CACHE = []
TOTAL = [0, 0, 0]
FOURS = [0, 0, 0]
CELL_COUNT = 0


# --------------------------------------------------------------- board helpers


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


def run_length(c, colour, dx, dy):
    """Length of the run of ``colour`` through ``c`` along one direction."""
    x, y = c % SIZE, c // SIZE
    total = 1
    for sign in (1, -1):
        cx, cy = x + dx * sign, y + dy * sign
        while 0 <= cx < SIZE and 0 <= cy < SIZE and CELLS[cy * SIZE + cx] == colour:
            total += 1
            cx += dx * sign
            cy += dy * sign
    return total


def wins(c, colour):
    """Would the stone just placed at ``c`` complete a winning run?"""
    runs = [run_length(c, colour, dx, dy) for dx, dy in DIRECTIONS]
    if RENJU and colour == BLACK:
        return WIN in runs
    return max(runs) >= WIN


def span_run(x, y, colour, dx, dy):
    """Inclusive step range ``[lo, hi]`` of the run of ``colour`` through x, y."""
    lo = 0
    hi = 0
    while True:
        cx, cy = x + dx * (lo - 1), y + dy * (lo - 1)
        if not (0 <= cx < SIZE and 0 <= cy < SIZE):
            break
        if CELLS[cy * SIZE + cx] != colour:
            break
        lo -= 1
    while True:
        cx, cy = x + dx * (hi + 1), y + dy * (hi + 1)
        if not (0 <= cx < SIZE and 0 <= cy < SIZE):
            break
        if CELLS[cy * SIZE + cx] != colour:
            break
        hi += 1
    return lo, hi


def fours_here(c, dx, dy):
    """How many distinct rows of four black's stone at ``c`` completes on one line.

    A row is identified by its four stones, not by the point that completes it:
    the two ends of an open four complete the same four stones and are one four,
    while ``X_XXX_X`` holds two different rows and is a double four on one line.
    """
    x, y = c % SIZE, c // SIZE
    rows = set()
    for step in range(-(WIN - 1), WIN):
        if step == 0:
            continue
        px, py = x + dx * step, y + dy * step
        if not (0 <= px < SIZE and 0 <= py < SIZE):
            continue
        p = py * SIZE + px
        if CELLS[p]:
            continue
        CELLS[p] = BLACK
        lo, hi = span_run(px, py, BLACK, dx, dy)
        CELLS[p] = 0
        # ``c`` sits ``-step`` from the probe, so a run that misses it did not
        # create a four through this move.
        if hi - lo + 1 != WIN or not (lo <= -step <= hi):
            continue
        rows.add(
            frozenset(
                (py + dy * k) * SIZE + px + dx * k for k in range(lo, hi + 1) if k != 0
            )
        )
    return len(rows)


def open_four_points(c, dx, dy, memo, depth):
    """Is there an empty point whose black stone would make a *legal* open four?

    The legality filter is the part the formal rule adds: a point that would
    itself be a double three, a double four or an overline cannot be the stone
    that turns a three into an open four, so the three is not a three.  Asking the
    verdict about that point is what recurses, and ``memo`` keeps the repeated
    questions cheap.  The probe is put back in a ``finally`` so a raise cannot
    leave a ghost stone behind.
    """
    x, y = c % SIZE, c // SIZE
    for step in range(-(WIN - 1), WIN):
        if step == 0:
            continue
        px, py = x + dx * step, y + dy * step
        if not (0 <= px < SIZE and 0 <= py < SIZE):
            continue
        p = py * SIZE + px
        if CELLS[p]:
            continue
        CELLS[p] = BLACK
        try:
            lo, hi = span_run(px, py, BLACK, dx, dy)
            e1x, e1y = px + dx * (lo - 1), py + dy * (lo - 1)
            e2x, e2y = px + dx * (hi + 1), py + dy * (hi + 1)
            open_four = (
                hi - lo + 1 == WIN - 1
                and lo <= -step <= hi
                and 0 <= e1x < SIZE
                and 0 <= e1y < SIZE
                and CELLS[e1y * SIZE + e1x] == 0
                and 0 <= e2x < SIZE
                and 0 <= e2y < SIZE
                and CELLS[e2y * SIZE + e2x] == 0
            )
            legal = open_four and (
                depth >= MAX_FORBIDDEN_DEPTH
                or not forbidden_verdict(p, memo, depth + 1)
            )
        finally:
            CELLS[p] = 0
        if legal:
            return True
    return False


def forbidden_verdict(c, memo, depth):
    """Whether black's stone already at ``c`` is forbidden, memoised by position.

    The key is the whole board because a probe places a stone before asking: two
    questions about the same stones and the same point always agree.
    """
    key = (bytes(CELLS), c)
    if key in memo:
        return memo[key]
    runs = [run_length(c, BLACK, dx, dy) for dx, dy in DIRECTIONS]
    if WIN in runs:
        verdict = False
    elif max(runs) > WIN:
        verdict = True
    else:
        fours = threes = 0
        for dx, dy in DIRECTIONS:
            rows = fours_here(c, dx, dy)
            if rows:
                fours += rows
            elif open_four_points(c, dx, dy, memo, depth):
                threes += 1
            if fours >= 2 or threes >= 2:
                break
        verdict = fours >= 2 or threes >= 2
    memo[key] = verdict
    return verdict


def is_forbidden_move(c):
    """Would a black stone at ``c`` break a renju restriction?

    Mirrors the referee: an exact five is judged before the restrictions, so a
    winning stone is never refused; only after that are overline and the double
    four/three counted.
    """
    if not RENJU or CELLS[c] != 0:
        return False
    CELLS[c] = BLACK
    try:
        return forbidden_verdict(c, {}, 0)
    finally:
        CELLS[c] = 0


def shape_value(c, colour):
    """Score the shapes a stone of ``colour`` at ``c`` would connect."""
    x, y = c % SIZE, c // SIZE
    total = 0
    for dx, dy in DIRECTIONS:
        run = 1
        open_ends = 0
        for sign in (1, -1):
            cx, cy = x + dx * sign, y + dy * sign
            while (
                0 <= cx < SIZE
                and 0 <= cy < SIZE
                and CELLS[cy * SIZE + cx] == colour
            ):
                run += 1
                cx += dx * sign
                cy += dy * sign
            if 0 <= cx < SIZE and 0 <= cy < SIZE and CELLS[cy * SIZE + cx] == 0:
                open_ends += 1
        total += line_value(run, open_ends)
    return total


# ------------------------------------------------------------- static evaluation


def line_scores(lid):
    """Score one full line for black and white, plus its four-window counts.

    A window containing both colours is dead and scores nothing.  The four-window
    count is what lets the search see an immediate win: a clean window of four
    stones plus one empty point means that empty point completes five.
    """
    black = white = 0
    black_fours = white_fours = 0
    for window in LINE_WINDOWS[lid]:
        mine = other = 0
        for c in window:
            value = CELLS[c]
            if value == BLACK:
                mine += 1
            elif value == WHITE:
                other += 1
        if mine and other:
            continue
        if mine:
            black += WINDOW_SCORE[mine]
            if mine == 4:
                black_fours += 1
        elif other:
            white += WINDOW_SCORE[other]
            if other == 4:
                white_fours += 1
    return black, white, black_fours, white_fours


def make(c, colour):
    """Place a stone, updating the incremental score; return undo information."""
    saved = []
    for lid in CELL_LINES[c]:
        a, b, fa, fb = LINE_CACHE[lid]
        saved.append((lid, a, b, fa, fb))
        TOTAL[BLACK] -= a
        TOTAL[WHITE] -= b
        FOURS[BLACK] -= fa
        FOURS[WHITE] -= fb
    CELLS[c] = colour
    for lid in CELL_LINES[c]:
        a, b, fa, fb = line_scores(lid)
        LINE_CACHE[lid] = (a, b, fa, fb)
        TOTAL[BLACK] += a
        TOTAL[WHITE] += b
        FOURS[BLACK] += fa
        FOURS[WHITE] += fb
    for q in NEAR[c]:
        NCOUNT[q] += 1
    return saved


def unmake(c, saved):
    CELLS[c] = 0
    for lid, a0, b0, fa0, fb0 in saved:
        a, b, fa, fb = LINE_CACHE[lid]
        TOTAL[BLACK] += a0 - a
        TOTAL[WHITE] += b0 - b
        FOURS[BLACK] += fa0 - fa
        FOURS[WHITE] += fb0 - fb
        LINE_CACHE[lid] = (a0, b0, fa0, fb0)
    for q in NEAR[c]:
        NCOUNT[q] -= 1


def evaluate(turn):
    """Static score from the point of view of ``turn``.

    A clean four-window for the side to move is an immediate win, which is the
    cheap way to stop the horizon from hiding a five.  Black on a renju board is
    excluded because its four-window may only become an overline.
    """
    if FOURS[turn] and not (RENJU and turn == BLACK):
        return WIN_SCORE
    return TOTAL[turn] - TOTAL[3 - turn]


def recount():
    """Rebuild every cache from ``CELLS``; used after the opening is placed."""
    TOTAL[BLACK] = TOTAL[WHITE] = 0
    FOURS[BLACK] = FOURS[WHITE] = 0
    for lid in range(len(LINE_WINDOWS)):
        a, b, fa, fb = line_scores(lid)
        LINE_CACHE[lid] = (a, b, fa, fb)
        TOTAL[BLACK] += a
        TOTAL[WHITE] += b
        FOURS[BLACK] += fa
        FOURS[WHITE] += fb
    for c in range(CELL_COUNT):
        NCOUNT[c] = 0
    for c in range(CELL_COUNT):
        if CELLS[c]:
            for q in NEAR[c]:
                NCOUNT[q] += 1


# ---------------------------------------------------------------------- search


def priority(c, turn):
    """Ordering score: what this stone builds for us and denies the opponent."""
    attack = shape_value(c, turn)
    defence = shape_value(c, 3 - turn)
    x, y = c % SIZE, c // SIZE
    centre = CENTRE - (abs(x - CENTRE) + abs(y - CENTRE)) // 2
    return attack * ATTACK_WEIGHT + defence + centre


def ordered_moves(turn, limit):
    """The best ``limit`` legal points, ordered deterministically."""
    ranked = []
    for c in range(CELL_COUNT):
        if CELLS[c] == 0 and NCOUNT[c] > 0:
            ranked.append((priority(c, turn), c))
    if not ranked:
        centre = CENTRE * SIZE + CENTRE
        if CELLS[centre] == 0:
            return [centre]
        for c in range(CELL_COUNT):
            if CELLS[c] == 0:
                return [c]
        return []
    ranked.sort(key=lambda item: (-item[0], item[1]))

    if RENJU and turn == BLACK:
        moves = []
        for _, c in ranked:
            if is_forbidden_move(c):
                continue
            moves.append(c)
            if len(moves) >= limit:
                return moves
        if moves:
            return moves
        # Every nearby point is forbidden; a distant point may still be legal.
        for c in range(CELL_COUNT):
            if CELLS[c] == 0 and not is_forbidden_move(c):
                return [c]
        return []
    return [c for _, c in ranked[:limit]]


class _Abort(Exception):
    """Raised inside the search when the per-move clock is exhausted."""


def negamax(turn, depth, ply, alpha, beta):
    if time.monotonic() > DEADLINE:
        raise _Abort
    if depth <= 0:
        return evaluate(turn)
    limit = SEARCH_BRANCH[ply] if ply < len(SEARCH_BRANCH) else SEARCH_BRANCH[-1]
    moves = ordered_moves(turn, limit)
    if not moves:
        return 0
    best = -WIN_SCORE
    for c in moves:
        saved = make(c, turn)
        try:
            if wins(c, turn):
                return WIN_SCORE - ply
            value = -negamax(3 - turn, depth - 1, ply + 1, -beta, -alpha)
        finally:
            unmake(c, saved)
        if value > best:
            best = value
            if value > alpha:
                alpha = value
                if alpha >= beta:
                    break
    return best


def root_search(me, depth):
    """Search every root move to ``depth``; raise ``_Abort`` when time runs out.

    Returning only after the whole root list has been scored is what makes the
    iterative deepening safe: a ply cut short mid-list is discarded rather than
    leaving a half-compared choice.
    """
    moves = ordered_moves(me, SEARCH_BRANCH[0])
    best_move = moves[0]
    best_value = -WIN_SCORE
    alpha = -WIN_SCORE
    for c in moves:
        if time.monotonic() > DEADLINE:
            raise _Abort
        saved = make(c, me)
        try:
            if wins(c, me):
                return c, WIN_SCORE
            value = -negamax(3 - me, depth - 1, 1, -WIN_SCORE, -alpha)
        finally:
            unmake(c, saved)
        if value > best_value:
            best_value = value
            best_move = c
            if value > alpha:
                alpha = value
    return best_move, best_value


def choose_move(me):
    """Win at once if possible, otherwise the deepest move the clock allows."""
    global DEADLINE, SPENT

    started = time.monotonic()
    moves = ordered_moves(me, SEARCH_BRANCH[0])
    if not moves:
        return None

    for c in moves:
        saved = make(c, me)
        try:
            if wins(c, me):
                SPENT += time.monotonic() - started
                return c
        finally:
            unmake(c, saved)

    remaining = BANK_GUARD - SPENT
    if remaining > 4.0 * MOVE_BUDGET:
        budget = MOVE_BUDGET
    else:
        budget = max(0.02, remaining / 4.0)
    DEADLINE = started + budget

    max_depth = SEARCH_DEPTH if SIZE <= 15 else BIG_DEPTH
    best = moves[0]
    previous = 0.0
    for depth in range(1, max_depth + 1):
        now = time.monotonic()
        # Branching grows a few hundred percent per ply; do not start a ply that
        # the remaining budget cannot plausibly finish, or the time is wasted.
        if depth > 1 and (now - started) + previous * 3.0 > budget:
            break
        try:
            move, value = root_search(me, depth)
        except _Abort:
            break
        previous = time.monotonic() - now
        best = move
        if value >= WIN_SCORE - depth:
            break
    SPENT += time.monotonic() - started
    return best


# ------------------------------------------------------------------------- setup


def prepare(size):
    global SIZE, CELL_COUNT, CELLS, NCOUNT, NEAR, CELL_LINES
    global LINE_WINDOWS, LINE_CACHE, TOTAL, FOURS

    SIZE = size
    CELL_COUNT = size * size
    CELLS = [0] * CELL_COUNT
    NCOUNT = [0] * CELL_COUNT
    TOTAL = [0, 0, 0]
    FOURS = [0, 0, 0]
    CELL_LINES = [[] for _ in range(CELL_COUNT)]
    LINE_WINDOWS = []

    for dx, dy in DIRECTIONS:
        for y in range(size):
            for x in range(size):
                px, py = x - dx, y - dy
                if 0 <= px < size and 0 <= py < size:
                    continue
                lid = len(LINE_WINDOWS)
                cells = []
                cx, cy = x, y
                while 0 <= cx < size and 0 <= cy < size:
                    c = cy * size + cx
                    cells.append(c)
                    CELL_LINES[c].append(lid)
                    cx += dx
                    cy += dy
                LINE_WINDOWS.append(
                    [tuple(cells[i : i + WIN]) for i in range(len(cells) - WIN + 1)]
                )

    LINE_CACHE = [(0, 0, 0, 0) for _ in LINE_WINDOWS]

    NEAR = [[] for _ in range(CELL_COUNT)]
    for y in range(size):
        for x in range(size):
            c = y * size + x
            near = []
            for yy in range(max(0, y - RADIUS), min(size, y + RADIUS + 1)):
                for xx in range(max(0, x - RADIUS), min(size, x + RADIUS + 1)):
                    if xx != x or yy != y:
                        near.append(yy * size + xx)
            NEAR[c] = near


# ----------------------------------------------------------------------- input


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


def main():
    first = sys.stdin.readline()
    if not first:
        return
    header = first.split()
    if len(header) != 4 or header[0] != "start":
        return

    colour, size, rule = header[1], header[2], header[3]
    global RENJU, CENTRE
    try:
        board_size = int(size)
    except ValueError:
        return
    RENJU = rule == "renju"
    CENTRE = (board_size - 1) // 2
    prepare(board_size)

    me = BLACK if colour == "black" else WHITE
    mine, theirs = set(), set()
    if not read_opening(colour, mine, theirs):
        return
    for x, y in mine:
        CELLS[y * SIZE + x] = me
    for x, y in theirs:
        CELLS[y * SIZE + x] = 3 - me
    recount()

    while True:
        move = read_move()
        if move is None:
            return
        x, y = move
        if x >= 0:
            make(y * SIZE + x, 3 - me)

        chosen = choose_move(me)
        if chosen is None:
            return
        make(chosen, me)
        sys.stdout.write(str(chosen % SIZE) + " " + str(chosen // SIZE) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
