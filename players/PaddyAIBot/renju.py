"""Python adaptation of mumuy/gobang JS strategy for Gomoku CI League.

Original strategy: https://github.com/mumuy/gobang (MIT, copyright Haole Zheng).
Adaptations: line protocol, deterministic ties, playable-cell filtering, and
Renju forbidden-move filtering matching this league referee.
"""
# The MIT License (MIT)
#
# Copyright (c) 2024 Haole Zheng
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import sys

DIRS = ((1, 0), (0, 1), (1, 1), (1, -1))

# scoreList from robot.js, verbatim order matters (first contained key wins).
SCORE_LIST = (
    ("11111", 900000),
    ("011110", 90000),
    ("1011101", 90000),
    ("11011011", 90000),
    ("111010111", 90000),
    ("001110", 40000),
    ("010110", 40000),
    ("011010", 40000),
    ("011100", 40000),
    ("1010101", 40000),
    ("11001011", 40000),
    ("11010011", 40000),
    ("111000111", 40000),
    ("01111", 35000),
    ("10111", 35000),
    ("11011", 35000),
    ("11101", 35000),
    ("11110", 35000),
    ("01110", 35000),
    ("111", 8000),
    ("1011", 7000),
    ("1101", 7000),
    ("10101", 6000),
    ("10011", 6000),
    ("11001", 6000),
    ("0110", 900),
    ("11", 800),
    ("101", 700),
    ("1001", 600),
    ("010", 90),
    ("1", 80),
    ("0", 70),
)


class Board:
    def __init__(self, size):
        self.size = size
        self.cells = {}
        self.centre = (size - 1) / 2

    def get(self, x, y):
        if 0 <= x < self.size and 0 <= y < self.size:
            return self.cells.get((x, y), 0)
        return -1  # border: like JS ??-1


def rule_string(board, x, y, role):
    """robot.js getStepScore rule construction for one point."""
    rules = []
    for dx, dy in DIRS:
        rule = ["1"]
        for n in range(1, 5):
            v = board.get(x - n * dx, y - n * dy)
            if v in (0, role):
                rule.insert(0, "1" if v else "0")
            else:
                break
        for n in range(1, 5):
            v = board.get(x + n * dx, y + n * dy)
            if v in (0, role):
                rule.append("1" if v else "0")
            else:
                break
        if len(rule) >= 5:
            rules.append("".join(rule))
    return rules


def step_score(board, x, y, role):
    if board.get(x, y) not in (0, role):
        return 0
    score = 0
    for rule in rule_string(board, x, y, role):
        for key, value in SCORE_LIST:
            if key in rule:
                score += value
                break
        score += len(rule) - 5
    return score


def forbidden(board, x, y):
    """Match arena.board.Board.forbidden for a hypothetical black move."""
    board.cells[(x, y)] = 1
    try:
        # The referee checks wins before forbidden moves; exact five therefore
        # takes precedence even if the same move also makes an overline.
        runs = []
        for dx, dy in DIRS:
            length = 1
            for sign in (-1, 1):
                step = 1
                while board.get(x + sign * step * dx, y + sign * step * dy) == 1:
                    length += 1
                    step += 1
            runs.append(length)
        if 5 in runs:
            return False
        if max(runs) > 5:
            return True

        fours = threes = 0
        for dx, dy in DIRS:
            five_points = []
            open_four_points = []
            for offset in range(-4, 5):
                if offset == 0:
                    continue
                px, py = x + offset * dx, y + offset * dy
                if board.get(px, py) != 0:
                    continue
                board.cells[(px, py)] = 1
                lo = hi = 0
                while board.get(x + (lo - 1) * dx, y + (lo - 1) * dy) == 1:
                    lo -= 1
                while board.get(x + (hi + 1) * dx, y + (hi + 1) * dy) == 1:
                    hi += 1
                exact_five = hi - lo + 1 == 5 and lo <= offset <= hi
                left = board.get(x + (lo - 1) * dx, y + (lo - 1) * dy)
                right = board.get(x + (hi + 1) * dx, y + (hi + 1) * dy)
                open_four = (hi - lo + 1 == 4 and lo <= offset <= hi
                             and left == 0 and right == 0)
                del board.cells[(px, py)]
                if exact_five:
                    five_points.append((px, py))
                if open_four:
                    open_four_points.append((px, py))
            if five_points:
                fours += 1
            elif open_four_points:
                threes += 1
        return fours >= 2 or threes >= 2
    finally:
        del board.cells[(x, y)]


def best_coord(board, role, renju_black=False):
    """Port of findBestCoord: own best vs opponent best with the 4000 override."""
    size = board.size
    own_list = []
    opp_role = 3 - role
    opp_list = []
    for x in range(size):
        for y in range(size):
            if board.get(x, y) != 0:
                continue
            if renju_black and forbidden(board, x, y):
                continue
            own_list.append((step_score(board, x, y, role), x, y))
            opp_list.append((step_score(board, x, y, opp_role), x, y))
    if not own_list:
        return None
    centre = board.centre
    pick = lambda items: max(items, key=lambda t: (t[0], -(abs(t[1] - centre) + abs(t[2] - centre))))
    own = pick(own_list)
    opp = pick(opp_list)
    # robot.js: if the opponent's best is >4000 above ours, take their point.
    if opp[0] > own[0] and opp[0] - own[0] > 4000:
        if not (renju_black and forbidden(board, opp[1], opp[2])):
            return opp[1], opp[2]
    return own[1], own[2]


def main():
    header = sys.stdin.readline().split()
    if len(header) != 4 or header[0] != "start":
        return
    try:
        size = int(header[2])
    except ValueError:
        return
    me = 1 if header[1] == "black" else 2
    renju = header[3] == "renju"
    board = Board(size)
    opening = sys.stdin.readline().split()
    if not opening or opening[0] != "opening":
        return
    try:
        nums = [int(v) for v in opening[1:]]
        for i in range(0, len(nums) - 1, 2):
            board.cells[(nums[i], nums[i + 1])] = 1 if (i // 2) % 2 == 0 else 2
    except ValueError:
        return
    while True:
        parts = sys.stdin.readline().split()
        if not parts:
            return
        try:
            x, y = int(parts[0]), int(parts[1])
        except ValueError:
            return
        if x >= 0:
            board.cells[(x, y)] = 3 - me
        move = best_coord(board, me, renju_black=renju and me == 1)
        if move is None:
            return
        board.cells[move] = me
        print(move[0], move[1], flush=True)


if __name__ == "__main__":
    main()
