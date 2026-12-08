"""PaddyAIBot Gomoku entry: tactical search plus positional scoring."""
import sys

DIRS = ((1, 0), (0, 1), (1, 1), (1, -1))


def line_count(board, x, y, dx, dy, who):
    n = 1
    for sign in (1, -1):
        cx, cy = x + sign * dx, y + sign * dy
        while board.get((cx, cy)) == who:
            n += 1
            cx += sign * dx
            cy += sign * dy
    return n


def ends(board, x, y, dx, dy, who):
    left = right = 0
    cx, cy = x - dx, y - dy
    while board.get((cx, cy)) == who:
        left += 1
        cx -= dx
        cy -= dy
    l_open = (cx, cy) not in board
    cx, cy = x + dx, y + dy
    while board.get((cx, cy)) == who:
        right += 1
        cx += dx
        cy += dy
    r_open = (cx, cy) not in board
    return left + right + 1, l_open, r_open


def winning(board, x, y, who, size):
    return any(line_count(board, x, y, dx, dy, who) >= 5 for dx, dy in DIRS)


def renju_legal(board, x, y, who, size, renju):
    if not renju or who != "black":
        return True
    board[(x, y)] = who
    ok = True
    if any(line_count(board, x, y, dx, dy, who) > 5 for dx, dy in DIRS):
        ok = False
    fours = threes = 0
    if ok:
        for dx, dy in DIRS:
            length, a, b = ends(board, x, y, dx, dy, who)
            if length == 4 and (a or b):
                fours += 1
            if length == 3 and a and b:
                threes += 1
        if fours >= 2 or threes >= 2:
            ok = False
    del board[(x, y)]
    return ok


def candidates(board, size):
    if not board:
        c = size // 2
        return [(c, c)]
    near = set()
    for x, y in board:
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                nx, ny = x + dx, y + dy
                if 0 <= nx < size and 0 <= ny < size and (nx, ny) not in board:
                    near.add((nx, ny))
    return list(near)


def shape_score(board, x, y, who):
    score = 0
    for dx, dy in DIRS:
        length, a, b = ends(board, x, y, dx, dy, who)
        openness = int(a) + int(b)
        if length >= 5:
            score += 1000000
        elif length == 4:
            score += 18000 if openness == 2 else 4500
        elif length == 3:
            score += 1800 if openness == 2 else 350
        elif length == 2:
            score += 180 if openness == 2 else 40
        score += openness * 3
    return score


def choose(board, mine, other, size, renju):
    pool = candidates(board, size)
    legal = [p for p in pool if renju_legal(board, p[0], p[1], mine, size, renju)]
    if not legal:
        legal = pool
    # Winning move, then forced block.  These checks are deliberately before
    # the heuristic so a quiet positional preference never misses a tactic.
    for x, y in legal:
        board[(x, y)] = mine
        won = winning(board, x, y, mine, size)
        del board[(x, y)]
        if won:
            return x, y
    enemy_moves = [p for p in pool if renju_legal(board, p[0], p[1], other, size, renju)]
    urgent = []
    for x, y in enemy_moves:
        board[(x, y)] = other
        won = winning(board, x, y, other, size)
        del board[(x, y)]
        if won:
            urgent.append((x, y))
    if urgent:
        blocked = [p for p in legal if p in urgent]
        if blocked:
            return max(blocked, key=lambda p: shape_score(board, p[0], p[1], mine))
    center = (size - 1) / 2

    def value(p):
        x, y = p
        board[(x, y)] = mine
        attack = shape_score(board, x, y, mine)
        del board[(x, y)]
        board[(x, y)] = other
        threat = shape_score(board, x, y, other)
        del board[(x, y)]
        central = max(0, int(size * 8 - (abs(x - center) + abs(y - center)) * 5))
        return attack * 2 + threat + central

    return max(legal, key=value)


def main():
    first = sys.stdin.readline().split()
    if len(first) != 4 or first[0] != "start":
        return
    try:
        size = int(first[2])
    except ValueError:
        return
    colour = first[1]
    renju = first[3] == "renju"
    board = {}
    opening = sys.stdin.readline().split()
    nums = []
    try:
        nums = [int(v) for v in opening[1:]] if opening and opening[0] == "opening" else []
    except ValueError:
        return
    for i in range(0, len(nums) - 1, 2):
        board[(nums[i], nums[i + 1])] = "black" if (i // 2) % 2 == 0 else "white"
    mine, other = colour, ("white" if colour == "black" else "black")
    while True:
        parts = sys.stdin.readline().split()
        if not parts:
            return
        try:
            x, y = int(parts[0]), int(parts[1])
        except (ValueError, IndexError):
            return
        if x >= 0:
            board[(x, y)] = other
        move = choose(board, mine, other, size, renju)
        if move is None:
            return
        board[move] = mine
        sys.stdout.write(f"{move[0]} {move[1]}\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
