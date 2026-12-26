"""Search-based gomoku player: 15x15 or 20x20, free-style or renju.

Line patterns are kept incrementally as base-3 codes, one per cell and line.
A move is chosen in three steps: a hunt for a win by threats (VCT, with
chains of fours, VCF, at every node), a guard that drops the candidate
moves after which the other side wins by threats, and a negamax alpha-beta
search with a transposition table and forced-move extensions over what is
left.  Under renju black's moves pass the referee's formal forbidden-move
test.  Board size and rule set are read from the ``start`` line.

The evaluation weights put a stronger premium on immediate five threats and
lower levels on double-four and double-three potentials, which measured
better in local series, and the clock spends a little more of the 30-second
bank per move while keeping a reserve for busy hosts.
"""

import gc
import random
import sys
import time

T0 = time.monotonic()

WIN = 10 ** 8
INF = 10 ** 9
MAXPLY = 44
# Candidates at the root and at each ply.  A 20x20 board has many more empty
# points worth a look, so it takes fewer of them to reach the same depth.
ROOT_K = 16
BRANCH = (16, 10, 8, 6, 5, 4)
MAXD = 12
DIRS = ((1, 0), (0, 1), (1, 1), (1, -1))

# What a stone on the centre of an 11-cell line would make there.  T_G3 is a
# three only by the referee's geometric test: one more stone makes four in a
# row with both ends open, although one end would then make an overline.
T_NONE, T_C2, T_O2, T_C3, T_O3, T_FOUR, T_O4, T_FIVE, T_OVER, T_D4, T_G3 = range(11)
SCORE = (0, 8, 60, 120, 900, 1100, 12000, 100000, 0, 0, 120)
# Category in the high bits, score in the low ones.
PACK = tuple(c << 18 | s for c, s in enumerate(SCORE))
# Penalty at a leaf for a chain of fours the opponent holds in reserve.
OVC = 8000

# What a stone on an empty cell would make, over all four lines through it.
L0, L_FOUR, L_THREE, L_33, L_43, L_44, L_FIVE, L_SUS, L_BAD, L_OFF = range(10)
BONUS = (0, 3000, 1000, 4000, 7000, 40000, 350000, 6000, 0, 0)

# A line holds eleven cells, the stone in the middle.  Five on either side is
# the least that tells an exact five from an overline for black under renju.
RUNW = [0] * 2048
LOW = [5] * 2048
HIW = [5] * 2048
for _m in range(2048):
    if _m >> 5 & 1:
        _lo = 5
        while _lo and _m >> (_lo - 1) & 1:
            _lo -= 1
        _hi = 5
        while _hi < 10 and _m >> (_hi + 1) & 1:
            _hi += 1
        RUNW[_m] = _hi - _lo + 1
        LOW[_m] = _lo
        HIW[_m] = _hi
REVW = [int(format(_i, "011b")[::-1], 2) for _i in range(2048)]

_MEMO = {}


def _shape(own, blk, exact):
    """Category of an own stone on bit 5 of an 11-cell line.

    ``own`` and ``blk`` are 11-bit masks of own stones and of blocked points
    (opponent stones or the edge).  ``exact`` is the renju rule for black:
    only exactly five wins, and two four-rows at once are a double four.
    """
    ro, rb = REVW[own], REVW[blk]
    if (ro, rb) < (own, blk):
        own, blk = ro, rb
    key = (own << 11) | blk | (exact << 22)
    res = _MEMO.get(key)
    if res is not None:
        return res
    occ = own | blk
    run = RUNW[own]
    if run == 5 or (run > 5 and not exact):
        res = T_FIVE
    elif run > 5:
        res = T_OVER
    else:
        pts = []
        rows = set()
        for j in range(11):
            if j != 5 and not occ >> j & 1:
                m2 = own | 1 << j
                r2 = RUNW[m2]
                if r2 == 5 or (r2 > 5 and not exact):
                    pts.append(j)
                    if exact:
                        rows.add(frozenset(k for k in range(LOW[m2], HIW[m2] + 1) if k != j))
        if exact and len(rows) > 1:
            res = T_D4
        elif len(pts) > 1:
            res = T_O4
        elif pts:
            res = T_FOUR
        else:
            cats = set()
            geo = False
            for j in range(11):
                if j == 5 or occ >> j & 1:
                    continue
                m2 = own | 1 << j
                cats.add(_shape(m2, blk, exact))
                if not geo and RUNW[m2] == 4:
                    lo, hi = LOW[m2], HIW[m2]
                    geo = (lo > 0 and hi < 10
                           and not occ >> (lo - 1) & 1 and not occ >> (hi + 1) & 1)
            # An open three is a line that one more stone turns into a straight
            # four; a closed three only into a simple four.
            if T_O4 in cats:
                res = T_O3
            elif geo and exact:
                res = T_G3
            elif T_FOUR in cats:
                res = T_C3
            elif T_C3 in cats:
                res = T_O2
            elif T_O2 in cats:
                res = T_C2
            else:
                res = T_NONE
    _MEMO[key] = res
    return res


KEYS = 59049
# The pattern tables are filled in as codes turn up.
# Which rule each colour's table answers for: [black, white].
PKIND = [False, False]


def _fill(tab, key, exact):
    """Answer an unseen base-3 code of the ten neighbours and remember it."""
    own = 32
    blk = 0
    k = key
    for i in range(10):
        st = k % 3
        k //= 3
        if st:
            j = i if i < 5 else i + 1
            if st == 1:
                own |= 1 << j
            else:
                blk |= 1 << j
    tab[key] = PACK[_shape(own, blk, exact)]
    return tab[key]


def _levels(exact):
    """Cell level for every combination of the four line categories.

    Under renju a black cell with two candidate threes is marked L_SUS: only
    the formal test on the whole board can tell a double three from a false
    one, so the caller settles it.
    """
    is4 = tuple(c in (T_FOUR, T_O4) for c in range(11))
    is3 = tuple(c == T_O3 for c in range(11))
    isg = tuple(c in (T_O3, T_G3) for c in range(11))
    bad = tuple(bool(exact) and c in (T_OVER, T_D4) for c in range(11))
    p4 = [0] * 121
    p3 = [0] * 121
    pg = [0] * 121
    p44 = [False] * 121
    p5 = [False] * 121
    pb = [False] * 121
    for a in range(11):
        for b in range(11):
            i = a * 11 + b
            p4[i] = is4[a] + is4[b]
            p3[i] = is3[a] + is3[b]
            pg[i] = isg[a] + isg[b]
            p44[i] = a == T_O4 or b == T_O4
            p5[i] = a == T_FIVE or b == T_FIVE
            pb[i] = bad[a] or bad[b]
    t = [0] * 14641
    for a in range(121):
        for b in range(121):
            n4 = p4[a] + p4[b]
            n3 = p3[a] + p3[b]
            both = pg[a] + pg[b]
            if p5[a] or p5[b]:
                lv = L_FIVE
            elif exact and (pb[a] or pb[b] or n4 > 1):
                # Overline, a double four on one line or two four-rows.
                lv = L_BAD
            elif n4 > 1 or p44[a] or p44[b]:
                # A straight four, or two crossing fours: nothing stops two
                # five points.  For black under renju a straight four with
                # two more threes may still be a double three, which only
                # the formal test can tell.
                lv = L_44 if not exact or both < 2 else L_SUS
            elif both > 1:
                # Two threes at once: a double three.  For black under renju
                # that is forbidden even next to a four, unless the formal
                # test says one of the threes is false.
                lv = L_SUS if exact else (L_43 if n4 else L_33)
            elif n4:
                lv = L_43 if n3 else L_FOUR
            elif n3:
                lv = L_THREE
            else:
                lv = L0
            t[a * 121 + b] = lv
    return t


LEL_G = _levels(False)

# 3 ** digit for every place of an 11-cell line; the centre holds no digit.
W3 = (1, 3, 9, 27, 81, 0, 243, 729, 2187, 6561, 19683)
MASK = 262143

# Position.  ``CB`` / ``CW`` hold one base-3 code per cell and line for the
# black and the white view; ``DCB`` / ``DCW`` the packed table answer.
N = 15
RENJU = False
TOTAL = 225
board = bytearray(TOTAL)
CB = CW = DCB = DCW = []
SSB = SSW = LB = LW = VB = VW = []
CELLB = CELLW = PB = PW = []
SETB = SETW = []
TOT = [0, 0]
CAND = set()
NCNT = []
AFF = RAY = NB2 = []
# Black cells whose stored level rests on a formal renju test, and a flag
# that says of every cell whether it is one of them.
RISK = set()
RISKFLAG = bytearray(TOTAL)
# Zobrist keys: HASH[0] is the position, VC remembers what a VCF found in it.
ZOB = [[], []]
HASH = [0]
VC = {}
# Positions already searched: (depth, bound kind, value, best move).
TT = {}
# The stones on the board, opening included.
HIST = []
TEMPLATE = None


def _refresh(p):
    """Rebuild every per-cell figure of the empty cell ``p`` from its codes."""
    b = p * 4
    x0 = PB[CB[b]]
    x1 = PB[CB[b + 1]]
    x2 = PB[CB[b + 2]]
    x3 = PB[CB[b + 3]]
    if x0 is None or x1 is None or x2 is None or x3 is None:
        x0 = _fill(PB, CB[b], PKIND[0])
        x1 = _fill(PB, CB[b + 1], PKIND[0])
        x2 = _fill(PB, CB[b + 2], PKIND[0])
        x3 = _fill(PB, CB[b + 3], PKIND[0])
    DCB[b] = x0
    DCB[b + 1] = x1
    DCB[b + 2] = x2
    DCB[b + 3] = x3
    y0 = PW[CW[b]]
    y1 = PW[CW[b + 1]]
    y2 = PW[CW[b + 2]]
    y3 = PW[CW[b + 3]]
    if y0 is None or y1 is None or y2 is None or y3 is None:
        y0 = _fill(PW, CW[b], PKIND[1])
        y1 = _fill(PW, CW[b + 1], PKIND[1])
        y2 = _fill(PW, CW[b + 2], PKIND[1])
        y3 = _fill(PW, CW[b + 3], PKIND[1])
    DCW[b] = y0
    DCW[b + 1] = y1
    DCW[b + 2] = y2
    DCW[b + 3] = y3
    ss = (x0 & MASK) + (x1 & MASK) + (x2 & MASK) + (x3 & MASK)
    SSB[p] = ss
    lv = CELLB[(x0 >> 18) * 1331 + (x1 >> 18) * 121 + (x2 >> 18) * 11 + (x3 >> 18)]
    if lv == L_SUS:
        lv = _resolve(p)
        RISK.add(p)
        RISKFLAG[p] = 1
    elif RISKFLAG[p]:
        RISK.discard(p)
        RISKFLAG[p] = 0
    LB[p] = lv
    SETB[lv].add(p)
    v = ss + BONUS[lv]
    VB[p] = v
    TOT[0] += v
    ss = (y0 & MASK) + (y1 & MASK) + (y2 & MASK) + (y3 & MASK)
    SSW[p] = ss
    lv = CELLW[(y0 >> 18) * 1331 + (y1 >> 18) * 121 + (y2 >> 18) * 11 + (y3 >> 18)]
    LW[p] = lv
    SETW[lv].add(p)
    v = ss + BONUS[lv]
    VW[p] = v
    TOT[1] += v


def _upd(p, dvb, dvw):
    """Move the codes of the cells around ``p`` by one stone of each colour."""
    bd = board
    cb = CB
    cw = CW
    db = DCB
    dw = DCW
    pb = PB
    pw = PW
    sb = SSB
    sw = SSW
    lb = LB
    lw = LW
    vb = VB
    vw = VW
    tb = CELLB
    tw = CELLW
    sbt = SETB
    swt = SETW
    tot = TOT
    bonus = BONUS
    risk = RISK
    flag = RISKFLAG
    for idx, m, cell, b4 in AFF[p]:
        empty = not bd[cell]
        k = cb[idx] + dvb * m
        cb[idx] = k
        if empty:
            pv = pb[k]
            if pv is None:
                pv = _fill(pb, k, PKIND[0])
            old = db[idx]
            if pv != old:
                db[idx] = pv
                v = sb[cell] + (pv & MASK) - (old & MASK)
                sb[cell] = v
                nl = tb[(db[b4] >> 18) * 1331 + (db[b4 + 1] >> 18) * 121
                        + (db[b4 + 2] >> 18) * 11 + (db[b4 + 3] >> 18)]
                if nl == L_SUS:
                    nl = _resolve(cell)
                    risk.add(cell)
                    flag[cell] = 1
                elif flag[cell]:
                    risk.discard(cell)
                    flag[cell] = 0
                ol = lb[cell]
                if nl != ol:
                    sbt[ol].discard(cell)
                    sbt[nl].add(cell)
                    lb[cell] = nl
                v += bonus[nl]
                tot[0] += v - vb[cell]
                vb[cell] = v
        k = cw[idx] + dvw * m
        cw[idx] = k
        if empty:
            pv = pw[k]
            if pv is None:
                pv = _fill(pw, k, PKIND[1])
            old = dw[idx]
            if pv != old:
                dw[idx] = pv
                v = sw[cell] + (pv & MASK) - (old & MASK)
                sw[cell] = v
                nl = tw[(dw[b4] >> 18) * 1331 + (dw[b4 + 1] >> 18) * 121
                        + (dw[b4 + 2] >> 18) * 11 + (dw[b4 + 3] >> 18)]
                ol = lw[cell]
                if nl != ol:
                    swt[ol].discard(cell)
                    swt[nl].add(cell)
                    lw[cell] = nl
                v += bonus[nl]
                tot[1] += v - vw[cell]
                vw[cell] = v


class Stop(Exception):
    """Raised when a threat search has made as many moves as it was allowed."""


# Moves made in the current threat search and how many it may make; nothing is
# counted while the allowance is zero.  VCAP is the allowance of one look for
# a chain of fours.
MCNT = [0]
MCAP = [0]
VCAP = 60


def make(p, s):
    """Put a stone of colour ``s`` (1 black, 2 white) on the empty cell ``p``."""
    if MCAP[0]:
        MCNT[0] += 1
        if MCNT[0] > MCAP[0]:
            raise Stop
    bd = board
    bd[p] = s
    HASH[0] ^= ZOB[s - 1][p]
    SETB[LB[p]].discard(p)
    TOT[0] -= VB[p]
    SETW[LW[p]].discard(p)
    TOT[1] -= VW[p]
    LB[p] = L_OFF
    LW[p] = L_OFF
    nc = NCNT
    cand = CAND
    cand.discard(p)
    for q in NB2[p]:
        n = nc[q] + 1
        nc[q] = n
        if n == 1 and not bd[q]:
            cand.add(q)
    if s == 1:
        _upd(p, 1, 2)
    else:
        _upd(p, 2, 1)


def unmake(p, s):
    """Take back :func:`make`."""
    board[p] = 0
    HASH[0] ^= ZOB[s - 1][p]
    if s == 1:
        _upd(p, -1, -2)
    else:
        _upd(p, -2, -1)
    _refresh(p)
    nc = NCNT
    cand = CAND
    for q in NB2[p]:
        n = nc[q] - 1
        nc[q] = n
        if not n:
            cand.discard(q)
    if nc[p]:
        cand.add(p)


def setup(n, renju):
    """Prepare the position for an ``n`` x ``n`` board under the given rules."""
    global N, RENJU, TOTAL, board, CB, CW, DCB, DCW, SSB, SSW, LB, LW, VB, VW
    global CELLB, CELLW, PB, PW, SETB, SETW, TOT, CAND, NCNT, AFF, RAY, NB2, RISK
    global RISKFLAG
    global ROOT_K, BRANCH
    N = n
    RENJU = renju
    TOTAL = n * n
    if n > 15:
        ROOT_K = 12
        BRANCH = (12, 8, 6, 5, 4, 3)
    rays = []
    touches = []
    near = []
    for y in range(n):
        for x in range(n):
            lines = []
            around = []
            neighbours = []
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    qx, qy = x + dx, y + dy
                    if (dx or dy) and 0 <= qx < n and 0 <= qy < n:
                        neighbours.append(qy * n + qx)
            for d, (dx, dy) in enumerate(DIRS):
                line = []
                for k in range(-5, 6):
                    qx, qy = x + dx * k, y + dy * k
                    if 0 <= qx < n and 0 <= qy < n:
                        q = qy * n + qx
                        line.append(q)
                        if k:
                            # ``p`` sits at place ``5 - k`` of the line through ``q``.
                            around.append((q * 4 + d, W3[5 - k], q, q * 4))
                    else:
                        line.append(-1)
                lines.append(tuple(line))
            rays.append(lines)
            touches.append(tuple(around))
            near.append(tuple(neighbours))
    RAY = rays
    AFF = touches
    NB2 = near
    board = bytearray(TOTAL)
    CB = [0] * (TOTAL * 4)
    for p in range(TOTAL):
        for d in range(4):
            line = rays[p][d]
            k = 0
            for j in range(11):
                if line[j] < 0:
                    k += 2 * W3[j]
            CB[p * 4 + d] = k
    CW = CB[:]
    # The pattern tables are filled in as codes turn up.
    PB = [None] * KEYS
    PW = [None] * KEYS
    CELLB = _levels(renju)
    CELLW = LEL_G
    PKIND[0] = bool(renju)
    PKIND[1] = False
    DCB = [0] * (TOTAL * 4)
    DCW = [0] * (TOTAL * 4)
    SSB = [0] * TOTAL
    SSW = [0] * TOTAL
    LB = [0] * TOTAL
    LW = [0] * TOTAL
    VB = [0] * TOTAL
    VW = [0] * TOTAL
    RISKFLAG = bytearray(TOTAL)
    SETB = [set() for _ in range(10)]
    SETW = [set() for _ in range(10)]
    TOT = [0, 0]
    for p in range(TOTAL):
        _refresh(p)
    CAND = set()
    NCNT = [0] * TOTAL
    RISK = set()
    rng = random.Random(20261214)
    ZOB[0] = [rng.getrandbits(64) for _ in range(TOTAL)]
    ZOB[1] = [rng.getrandbits(64) for _ in range(TOTAL)]
    del HIST[:]
    HASH[0] = 0
    _template()


def _template():
    """Keep a copy of the empty board's figures: a search that runs out of
    time stops wherever it is, and the position is then restored from here."""
    global TEMPLATE
    TEMPLATE = (
        CB[:], CW[:], DCB[:], DCW[:], SSB[:], SSW[:], LB[:], LW[:], VB[:], VW[:], TOT[:],
        [set(t) for t in SETB], [set(t) for t in SETW],
    )


def _rebuild():
    """Put the position back from the stones that were really played."""
    global CB, CW, DCB, DCW, SSB, SSW, LB, LW, VB, VW, TOT, SETB, SETW, NCNT
    t = TEMPLATE
    CB = t[0][:]
    CW = t[1][:]
    DCB = t[2][:]
    DCW = t[3][:]
    SSB = t[4][:]
    SSW = t[5][:]
    LB = t[6][:]
    LW = t[7][:]
    VB = t[8][:]
    VW = t[9][:]
    TOT = t[10][:]
    SETB = [set(x) for x in t[11]]
    SETW = [set(x) for x in t[12]]
    board[:] = bytes(TOTAL)
    CAND.clear()
    NCNT = [0] * TOTAL
    RISK.clear()
    RISKFLAG[:] = bytes(TOTAL)
    HASH[0] = 0
    for p, s in HIST:
        make(p, s)

def _run(x, y, dx, dy):
    """Black stones in a row through (x, y) along one line."""
    bd = board
    n = 1
    cx, cy = x + dx, y + dy
    while 0 <= cx < N and 0 <= cy < N and bd[cy * N + cx] == 1:
        n += 1
        cx += dx
        cy += dy
    cx, cy = x - dx, y - dy
    while 0 <= cx < N and 0 <= cy < N and bd[cy * N + cx] == 1:
        n += 1
        cx -= dx
        cy -= dy
    return n


def _span(px, py, dx, dy):
    """Inclusive step range of the black run through (px, py)."""
    bd = board
    lo = 0
    while True:
        cx, cy = px + dx * (lo - 1), py + dy * (lo - 1)
        if not (0 <= cx < N and 0 <= cy < N) or bd[cy * N + cx] != 1:
            break
        lo -= 1
    hi = 0
    while True:
        cx, cy = px + dx * (hi + 1), py + dy * (hi + 1)
        if not (0 <= cx < N and 0 <= cy < N) or bd[cy * N + cx] != 1:
            break
        hi += 1
    return lo, hi


def _fours(x, y, dx, dy):
    """Distinct rows of four black stones that pass through (x, y)."""
    bd = board
    rows = []
    for step in range(-4, 5):
        if step == 0:
            continue
        px, py = x + dx * step, y + dy * step
        if not (0 <= px < N and 0 <= py < N) or bd[py * N + px]:
            continue
        q = py * N + px
        bd[q] = 1
        lo, hi = _span(px, py, dx, dy)
        bd[q] = 0
        if hi - lo + 1 != 5 or not lo <= -step <= hi:
            continue
        stones = frozenset((px + dx * k, py + dy * k) for k in range(lo, hi + 1) if k != 0)
        if stones not in rows:
            rows.append(stones)
    return rows


def _threes(x, y, dx, dy, depth):
    """Empty points whose black stone would make an open four of exactly four."""
    bd = board
    pts = 0
    for step in range(-4, 5):
        if step == 0:
            continue
        px, py = x + dx * step, y + dy * step
        if not (0 <= px < N and 0 <= py < N) or bd[py * N + px]:
            continue
        q = py * N + px
        bd[q] = 1
        lo, hi = _span(px, py, dx, dy)
        ok = hi - lo + 1 == 4 and lo <= -step <= hi
        if ok:
            ax, ay = px + dx * (lo - 1), py + dy * (lo - 1)
            bx, by = px + dx * (hi + 1), py + dy * (hi + 1)
            ok = (0 <= ax < N and 0 <= ay < N and not bd[ay * N + ax]
                  and 0 <= bx < N and 0 <= by < N and not bd[by * N + bx])
        if ok and depth < 16 and _judge(px, py, depth + 1) is not None:
            ok = False
        bd[q] = 0
        if ok:
            pts += 1
    return pts


def _judge(x, y, depth):
    """Why the black stone on (x, y) is forbidden, or None when it is legal.

    Same test as the referee's: a five is never forbidden, then overline,
    then two four-rows, then two threes whose extension points are legal.
    """
    runs = [_run(x, y, dx, dy) for dx, dy in DIRS]
    if 5 in runs:
        return None
    if max(runs) > 5:
        return 1
    fours = 0
    threes = 0
    for dx, dy in DIRS:
        rows = _fours(x, y, dx, dy)
        if rows:
            fours += len(rows)
        elif _threes(x, y, dx, dy, depth):
            threes += 1
    if fours >= 2 or threes >= 2:
        return 1
    return None


def forbid(p):
    """True when a black stone on the empty cell ``p`` would be forbidden."""
    if not RENJU:
        return False
    bd = board
    bd[p] = 1
    verdict = _judge(p % N, p // N, 0)
    bd[p] = 0
    return verdict is not None


def _resolve(p):
    """Level of an empty cell where black has two candidate threes: the formal
    test tells a forbidden double three from the real shapes that remain."""
    if forbid(p):
        return L_BAD
    b = p * 4
    n4 = 0
    n3 = 0
    straight = False
    for d in range(4):
        c = DCB[b + d] >> 18
        if c == T_O4:
            straight = True
            n4 += 1
        elif c == T_FOUR:
            n4 += 1
        elif c == T_O3:
            n3 += 1
    if straight:
        return L_44
    if n4 and n3:
        return L_43
    if n4:
        return L_FOUR
    if n3:
        return L_THREE
    return L0


def _settle(p):
    """Redo the formal renju test for an empty cell whose stored level rests
    on one, and move the cell to the level that comes out of it."""
    ol = LB[p]
    nl = _resolve(p)
    if nl != ol:
        SETB[ol].discard(p)
        SETB[nl].add(p)
        LB[p] = nl
        v = SSB[p] + BONUS[nl]
        TOT[0] += v - VB[p]
        VB[p] = v


def _black_ok(p):
    """True when black may legally play on the empty cell ``p``: always the
    formal test, never the stored level, which may lag a stone behind."""
    if not RENJU:
        return True
    return not forbid(p)


def blocks(s):
    """Empty cells where ``s`` may play to take the sting out of every
    straight-four or double-four move of the opponent.

    A straight four has to be weakened on its own line, below a straight
    four; a double four on one of its two lines, below any four; a cell that
    makes three fours or more can only be taken.  A cell qualifies when it
    does that for every threatening cell: either it is that cell, or it lies
    on one of the lines that may be weakened and does weaken them."""
    o = 3 - s
    if o == 1:
        co, to, o44 = CB, PB, SETB[L_44]
    else:
        co, to, o44 = CW, PW, SETW[L_44]
    bd = board
    # (threatening cell, what the weakened line must fall below, its lines)
    groups = []
    for p in o44:
        b = p * 4
        # T_G3 is a three that only the referee's geometric test counts; it is
        # not a fourth line and must not raise the bar for a block.
        fours = [(b + d, RAY[p][d], to[co[b + d]] >> 18)
                 for d in range(4) if to[co[b + d]] >> 18 in (T_FOUR, T_O4)]
        if len(fours) == 1:
            groups.append((p, T_O4, fours))
        elif len(fours) == 2:
            straight = [f for f in fours if f[2] == T_O4]
            groups.append((p, T_FOUR, straight or fours))
        else:
            groups.append((p, T_FIVE, []))
    cand = set()
    for p, _, options in groups:
        cand.add(p)
        for _, line, _ in options:
            for c in line:
                if c >= 0 and not bd[c]:
                    cand.add(c)
    out = []
    for c in cand:
        if bd[c]:
            continue
        ok = True
        for p, limit, options in groups:
            # Taking the threatening cell itself ends that threat.
            if c != p:
                hit = False
                for idx, line, _ in options:
                    if c in line:
                        # The stone of ``s`` is a blocker in the opponent's view.
                        k = co[idx] + 2 * W3[line.index(c)]
                        pv = to[k]
                        if pv is None:
                            pv = _fill(to, k, PKIND[o - 1])
                        if pv >> 18 < limit:
                            hit = True
                            break
                if not hit:
                    ok = False
                    break
        if ok and not (RENJU and s == 1 and not _black_ok(c)):
            out.append(c)
    if out and RENJU and o == 1 and _liftable():
        # Under renju a white stone can lift the forbidden status of a black
        # cell that holds a straight four besides what forbids it, and a cell
        # that was no threat because it was forbidden may become a straight
        # four.  Only playing the block tells, so each one is tried.
        tried = []
        for c in out:
            make(c, s)
            left = not SETB[L_44]
            unmake(c, s)
            if left:
                tried.append(c)
        out = tried
    out.sort(key=lambda c: -(VB[c] + VW[c]))
    return out


def _liftable():
    """True when a white stone could turn a forbidden black cell into a legal
    straight four.  Such a cell holds a straight four besides what forbids
    it; any other forbidden cell stays below a straight four."""
    for q in SETB[L_BAD]:
        b = q * 4
        if T_O4 in (DCB[b] >> 18, DCB[b + 1] >> 18, DCB[b + 2] >> 18, DCB[b + 3] >> 18):
            return True
    return False


def _lift(e):
    """True when a white stone on ``e`` could make a forbidden point of black
    legal: one lies on a line through ``e``.  Under renju a forced block can
    do that, so there a four that adds nothing is still followed when its
    block could."""
    ray = RAY[e]
    lb = LB
    for d in range(4):
        for q in ray[d]:
            if q >= 0 and lb[q] == L_BAD:
                return True
    return False


def vcf(s, depth):
    """True when ``s``, to move, wins by a chain of fours.  Neither side may
    have a five pending and ``s`` has no straight four, as in the caller.

    Only fours that add a four-making point are followed: one that adds
    nothing cannot be part of a winning chain, because the forced block can
    only get in the way.  A four adds a point exactly when it also makes a
    three on another line.  The one exception is black under renju, where a
    block may lift a forbidden point.

    ``VC`` remembers what a position holds.  A search that runs out of its
    allowance of moves remembers nothing.
    """
    o = 3 - s
    if s == 1:
        s1, s5, s43, s44 = SETB[L_FOUR], SETB[L_FIVE], SETB[L_43], SETB[L_44]
        o5 = SETW[L_FIVE]
        db = DCB
    else:
        s1, s5, s43, s44 = SETW[L_FOUR], SETW[L_FIVE], SETW[L_43], SETW[L_44]
        o5 = SETB[L_FIVE]
        db = DCW
    if s5:
        return True
    if len(o5) > 1:
        return False
    key = (HASH[0] << 1) | s
    known = VC.get(key)
    if known is not None and (known > 0 or depth <= -known):
        return known > 0
    if depth <= 0:
        return False
    if time.monotonic() > DEADLINE:
        raise Abort
    if o5:
        # A four of the opponent's leaves only its block, and only when that
        # block is itself a four.
        m = next(iter(o5))
        if s == 1 and RENJU and not _black_ok(m):
            return False
        lv = LB[m] if s == 1 else LW[m]
        if lv != L_FOUR and lv != L_43:
            return False
        moves = ((m, True),)
    else:
        if s44:
            # An open three with the move: the straight four cannot be stopped.
            return True
        lift = s == 1 and RENJU and bool(SETB[L_BAD])
        moves = [(m, True) for m in s43]
        for m in s1:
            b = m * 4
            cats = (db[b] >> 18, db[b + 1] >> 18, db[b + 2] >> 18, db[b + 3] >> 18)
            adds = T_C3 in cats or T_O3 in cats or T_G3 in cats
            if adds or lift:
                moves.append((m, adds))
        if not moves:
            VC[key] = -99
            return False
    won = False
    for m, adds in moves:
        make(m, s)
        try:
            if len(s5) > 1:
                won = True
            else:
                e = next(iter(s5))
                if o == 1 and RENJU and not _black_ok(e):
                    won = True
                elif adds or _lift(e):
                    make(e, o)
                    try:
                        won = vcf(s, depth - 1)
                    finally:
                        unmake(e, o)
        finally:
            unmake(m, s)
        if won:
            break
    VC[key] = depth if won else -depth
    return won


def _vcf(s, depth):
    """Run :func:`vcf` on a small allowance of moves inside the current search.
    When the allowance runs out nothing is proven either way."""
    cap, count = MCAP[0], MCNT[0]
    room = cap - count if cap else VCAP
    if room > VCAP:
        room = VCAP
    if room <= 0:
        raise Stop
    MCAP[0], MCNT[0] = room, 0
    try:
        return vcf(s, depth)
    except Stop:
        CUTS[0] += 1
        return False
    finally:
        used = MCNT[0]
        MCAP[0], MCNT[0] = cap, count + used


# Depth of the chain of fours looked for at every node of the threat search.
VDEPTH = 6
# How many looks for a chain of fours were cut short so far.  A threat
# position is only remembered as holding no win when none was cut inside
# its search: a cut look has proven nothing.
CUTS = [0]
# Threat positions searched to the end: a win (positive) or the depth down to
# which there is none (negative).  TMOVE holds the first threat of a win.
TRC = {}
TMOVE = [-1]
# The threat that won most recently at each depth, tried first elsewhere.
KILL = {}


def _attack(a, depth, top=False):
    """True when ``a``, to move, forces a win with threats: fours, threes and
    the double threats they build.  No five of ``a`` may be pending and the
    opponent may hold at most one.  Each threat costs one depth and the replies
    cost none, so ``depth`` is the number of threats left and the last one has
    to be a double threat.  With ``top`` the first move of the chain is left
    in TMOVE.

    The search stops with :class:`Abort` at the deadline and with
    :class:`Stop` at its allowance of moves; the stones are taken back on
    the way out, and only what was searched to the end is remembered.
    """
    d = 3 - a
    if a == 1:
        a5, a44 = SETB[L_FIVE], SETB[L_44]
        a1, a3, a43, a33 = SETB[L_FOUR], SETB[L_THREE], SETB[L_43], SETB[L_33]
        d5 = SETW[L_FIVE]
        vb = VB
    else:
        a5, a44 = SETW[L_FIVE], SETW[L_44]
        a1, a3, a43, a33 = SETW[L_FOUR], SETW[L_THREE], SETW[L_43], SETW[L_33]
        d5 = SETB[L_FIVE]
        vb = VW
    if a5:
        return True
    if len(d5) > 1:
        return False
    key = (HASH[0] << 2) | a - 1
    known = TRC.get(key)
    if known is not None and (known > 0 or depth <= -known):
        return known > 0
    if time.monotonic() > DEADLINE:
        raise Abort
    cuts = CUTS[0]
    if d5:
        # The opponent's four comes first: block it, then the threats go on.
        m = next(iter(d5))
        if a == 1 and RENJU and not _black_ok(m):
            won = False
        else:
            make(m, a)
            try:
                won = _defend(d, depth)
            finally:
                unmake(m, a)
        if won or CUTS[0] == cuts:
            TRC[key] = depth + 1 if won else -depth
        return won
    if a44:
        return True
    if depth <= 0:
        return False
    if (a1 or a43) and _vcf(a, VDEPTH):
        TRC[key] = 1
        return True
    # Double threats first, then the most promising threes, then a few fours
    # that keep the initiative.
    moves = list(a43) + list(a33)
    if depth > 1:
        threes = list(a3)
        threes.sort(key=lambda p: -vb[p])
        del threes[6:]
        fours = sorted(a1, key=lambda p: -vb[p])[:3]
        moves += fours + threes
    else:
        moves.sort(key=lambda p: -vb[p])
    killer = KILL.get(depth)
    if killer is not None and killer in moves:
        moves.remove(killer)
        moves.insert(0, killer)
    won = False
    for m in moves:
        if time.monotonic() > DEADLINE:
            raise Abort
        make(m, a)
        try:
            won = _defend(d, depth - 1)
        finally:
            unmake(m, a)
        if won:
            if top:
                TMOVE[0] = m
            KILL[depth] = m
            break
    if won or CUTS[0] == cuts:
        TRC[key] = depth + 1 if won else -depth
    return won


def _defend(d, depth):
    """True when ``d``, to move, has no answer to the threats on the board:
    every block and every four of its own still loses."""
    a = 3 - d
    if d == 1:
        d5, d1, d43 = SETB[L_FIVE], SETB[L_FOUR], SETB[L_43]
        d44 = SETB[L_44]
        a5, a44 = SETW[L_FIVE], SETW[L_44]
    else:
        d5, d1, d43 = SETW[L_FIVE], SETW[L_FOUR], SETW[L_43]
        d44 = SETW[L_44]
        a5, a44 = SETB[L_FIVE], SETB[L_44]
    if d5:
        return False
    if len(a5) > 1:
        return True
    if a5:
        # The attacker's four leaves only its block.
        e = next(iter(a5))
        if d == 1 and RENJU and not _black_ok(e):
            return True
        make(e, d)
        try:
            return _attack(a, depth)
        finally:
            unmake(e, d)
    if not a44:
        return False
    if d44:
        # Against a bare three the defender may make a straight four of its
        # own, and nothing the attacker holds can answer two five points.
        return False
    key = (HASH[0] << 2) | 2 | d - 1
    known = TRC.get(key)
    if known is not None and (known > 0 or depth <= -known):
        return known > 0
    if time.monotonic() > DEADLINE:
        raise Abort
    cuts = CUTS[0]
    blocks_ = blocks(d)
    fours = [p for p in d43 if p not in blocks_]
    fours += [p for p in d1 if p not in blocks_ and p not in d43]
    # A four of one's own is the likeliest way out, so it is tried first.
    replies = fours + blocks_
    if not replies:
        TRC[key] = 1
        return True
    won = True
    for r in replies:
        if time.monotonic() > DEADLINE:
            raise Abort
        make(r, d)
        try:
            won = _attack(a, depth)
        finally:
            unmake(r, d)
        if not won:
            break
    if won or CUTS[0] == cuts:
        TRC[key] = depth + 1 if won else -depth
    return won


def _vct(s, depth, budget, top=False):
    """Run the threat search for ``s`` on an allowance of ``budget`` moves,
    or without one when it is zero.  When the allowance runs out the answer
    is that no win was found."""
    cap, count = MCAP[0], MCNT[0]
    MCAP[0], MCNT[0] = budget, 0
    try:
        return _attack(s, depth, top)
    except Stop:
        if not budget:
            raise
        return False
    finally:
        MCAP[0], MCNT[0] = cap, count


def gen(s, k):
    """The ``k`` empty cells that look best for ``s``, own value plus the
    value they deny the opponent."""
    if s == 1:
        vb, other, vl, bad = VB, VW, LB, L_BAD
    else:
        vb, other, vl, bad = VW, VB, LW, -1
    arr = []
    ap = arr.append
    for p in CAND:
        if vl[p] != bad:
            ap((vb[p] + other[p], p))
    arr.sort(reverse=True)
    return [p for _, p in arr[:k]]


# --- opening book: found with searches of forty seconds per move ---
# Black's first move in every opening of the league, and white's answers to
# the first moves the league's other entries make.  One item per position:
# the board, the stones in order and the move, every cell written with two
# signs of the alphabet below.
_BOOK_SIZE = {"a": (15, False), "b": (20, False), "c": (15, True), "d": (20, True)}
_BOOK_SIGNS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz+~"
_BOOK_TEXT = (
    "a1m1~201n2D.a1m1~201n1W1G.a1m1~201n1W1G2D1H.a1m1~201n1W1G2G2W.a1m1~201n1W1G2W2G.a1m1~201n1Z2G.a1"
    "m1~201n1Z2G1Y1X.a1m1~201n1Z2G1o1a.a1m1~201n1Z2G212F.a1m1~201n2G2W.a1m1~201n2G2W1G1W.a1m1~201n2G2"
    "W1W1G.a1m1~201n2G2W2D2F.a1m1n1+.a1m1n1W1~.a1m1n1+1X.a1m1n1W1~2D1+.a1m1n1+1X1H1W.a1m1n1W1~201G.a1"
    "m1n1+1X1Y2C.a1m1n1W1~1Z1Y.a1m1n1+1X2120.a1m1n1Y1K.a1m1n202G.a1m1n1Y1K1+1o.a1m1n202G1W1o.a1m1n1Y1"
    "K1Z1X.a1m1n202G211~.a1m1n1Y1K1o1I.a1m1n202G1o2E.a1m201~.a1m201W1Y1I.a1m201W1Y1G2F.a1m201W1Y1G2F1"
    "J2j.a1m201W1Y1G2F1n1k.a1m201W1Y1G2F2U2E.a1m201W1Y1I1n.a1m201W1Y1I1n140s.a1m201W1Y1I1n1J1H.a1m201"
    "W1Y1I1n2F1~.a1m201W1Y1J1+.a1m201W1Y1J1+1z1G.a1m201W1Y1J1+1I1~.a1m201W1Y1J1+1~2E.a1m201W1Y1n1o.a1"
    "m201W1Y1n1o2S1a.a1m201W1Y1n1o1I1a.a1m201W1Y1n1o2E1~.a1m201l1k.a1m201X1I.a1m201l1k1+2D.a1m201X1I1"
    "Y1Z.a1m201l1k1~1X.a1m201X1I1n1l.a1m201l1k1o1~.a1m201X1I2E1n.a1m201~1X.a1m201n1l.a1m201~1X2E2T.a1"
    "m201n1l1o1p.a1m201~1X2T2E.a1m201n1l1p1o.a1m201~1X1n1l.a1m201n1l1~1X.a1m201o1p.a1m202E2T.a1m201o1"
    "p1l1k.a1m202E2T1X1I.a1m201o1p211l.a1m202E2T2F1X.a1m201o1p221Y.a1m202E2T2U1+.a1m1o1~.a1m1o1I1X.a1"
    "m1o2E1~.a1m1o1I1X1W1G.a1m1o2E1~1+2C.a1m1o1I1X1Y1+.a1m1o2E1~201W.a1m1o1I1X1n1J.a1m1o2E1~1n2F.a1m1"
    "o1X1~.a1m1o1~1X.a1m1o1X1~1I1Z.a1m1o1~1X2E21.a1m1o1X1~1n21.a1m1o1~1X1n1Z.a1m1o1X1~211n.a1m1o1~1X1"
    "Z1n.a1m1o1a1Y.a1m1o2220.a1m1o1a1Y1I22.a1m1o22202E1a.a1m1o1a1Y222H.a1m1o22201a1L.a1m1o1a1Y2I20.a1"
    "m1o22201M1Y.a1m211n.a1m211l1n.a1m211l1n1H1+.a1m211l1n1X1~.a1m211l1n2X2F.a1m211+1Y.a1m211+1Y1X1~."
    "a1m211+1Y1~2E.a1m211+1Y201W.a1m211Y20.a1m211Y201+1K.a1m211Y201~1X.a1m211Y20221+.c1m1~201n2D.c1m1"
    "~201n1W1G.c1m1~201n1W1G2D1Z.c1m1~201n1W1G2G2W.c1m1~201n1W1G2W2G.c1m1~201n1Z1W.c1m1~201n1Z1W1X1l."
    "c1m1~201n1Z1W1Y1a.c1m1~201n1Z1W1o1a.c1m1~201n2G2W.c1m1~201n2G2W1G1W.c1m1~201n2G2W1W1G.c1m1~201n2"
    "G2W1Z2D.c1m1n1X.c1m1n1W1~.c1m1n1+1X.c1m1n1W1~2D1H.c1m1n1+1X1H2D.c1m1n1W1~202G.c1m1n1+1X1Y1K.c1m1"
    "n1W1~1Z1V.c1m1n1+1X211z.c1m1n1Y1K.c1m1n202G.c1m1n1Y1K1+1X.c1m1n202G1W1~.c1m1n1Y1K1Z1X.c1m1n202G2"
    "11~.c1m1n1Y1K1o1I.c1m1n202G1o2E.c1m202E.c1m201W1Y1I.c1m201W1Y1G10.c1m201W1Y1G10121H.c1m201W1Y1G1"
    "01J1I.c1m201W1Y1G101n1l.c1m201W1Y1I1~.c1m201W1Y1I1~1y1k.c1m201W1Y1I1~1k1y.c1m201W1Y1I1~141k.c1m2"
    "01W1Y1J1n.c1m201W1Y1J1n1G1H.c1m201W1Y1J1n2F2E.c1m201W1Y1J1n2U1~.c1m201W1Y1n1o.c1m201W1Y1n1o2S1a."
    "c1m201W1Y1n1o1I1a.c1m201W1Y1n1o2E1I.c1m201l1k.c1m201X1I.c1m201l1k1+2D.c1m201X1I1Y1Z.c1m201l1k1n2"
    "E.c1m201X1I1~1o.c1m201l1k1o1Y.c1m201X1I2E1+.c1m201o1l.c1m202E1X.c1m201o1l1+1Y.c1m202E1X1Y1+.c1m2"
    "01o1l1~1X.c1m202E1X1n1l.c1m201o1l1p1n.c1m202E1X2T1~.c1m1o1K.c1m1o1I1~.c1m1o2E1X.c1m1o1I1~1n21.c1"
    "m1o2E1X1n1Z.c1m1o1I1~202G.c1m1o2E1X1Y1K.c1m1o1I1~1K1H.c1m1o2E1X2G2D.c1m1o1X1~.c1m1o1~1X.c1m1o1X1"
    "~1I20.c1m1o1~1X2E1Y.c1m1o1X1~1n21.c1m1o1~1X1n1Z.c1m1o1X1~201W.c1m1o1~1X1Y1+.c1m211X.c1m211l1X.c1"
    "m211l1X1H1n.c1m211l1X1n1o.c1m211l1X1o1n.c1m211+1Y.c1m211+1Y2Q1n.c1m211+1Y1~1X.c1m211+1Y201W.c1m2"
    "11Y1K.c1m211Y1K1Z1a.c1m211Y1K1o1I.c1m211Y1K2G1o.b2z3H3I2+3a.b2z3H3I2+2e2J.b2z3H3I2+2e2J2h2f.b2z3"
    "H3I2+2e2J3d3y.b2z3H3I2+2e2J3y3d.b2z3H3I2+3d2e.b2z3H3I2+3d2e3b3u.b2z3H3I2+3d2e3y4H.b2z3H3I2+3d2e4"
    "H3y.b2z2+3G.b2z2+3G3Z.b2z2+3G3Z3H3b.b2z2+3G3Z3b3H.b2z2+3G3Z2g2f.b2z2+2g2f.b2z2+2g2f3Z3G.b2z2+2g2"
    "f3J2~.b2z2+2g2f3e1~.b2z2+3I3H.b2z2+3I3H3t2O.b2z2+3I3H3a3b.b2z2+3I3H3y3d.b2z3I2~.b2z3I2e2g2J.b2z3"
    "I2e2g2J2+.b2z3I2e2g2J2+222L.b2z3I2e2g2J2+2M2K.b2z3I2e2g2J2+3c3b.b2z3I2e2g2+2~.b2z3I2e2g2+2~3u2i."
    "b2z3I2e2g2+2~2L3b.b2z3I2e2g2+2~3b3H.b2z3I2e2g3c2y.b2z3I2e2g3c2y2f2L.b2z3I2e2g3c2y3H2M.b2z3I2e2g3"
    "c2y3b3a.b2z3I2y2+.b2z3I2y2+2M3w.b2z3I2y2+2g2N.b2z3I2y2+3c2d.b2z3I2~30.b2z3I2~302y2+.b2z3I2~303J2"
    "h.b2z3I2~303K2g.b2z2~3H.b2z2~2f3H.b2z2~2f3H2L3I.b2z2~2f3H2+3J.b2z2~2f3H3J2+.b2z2~3H3I.b2z2~3H3I2"
    "L3b.b2z2~3H3I3b3v.b2z2~3H3I3v3b.b2z2~3b3H.b2z2~3b3H3G3Z.b2z2~3b3H3I3d.b2z2~3b3H3d3I.b2z3J2+.b2z3"
    "J2y2+.b2z3J2y2+2K3G.b2z3J2y2+2f3H.b2z3J2y2+3z3c.b2z3J3G2g.b2z3J3G2g2e2y.b2z3J3G2g3H2f.b2z3J3G2g3"
    "I2e.b2z3J2g3I.b2z3J2g3I3G2N.b2z3J2g3I3H3b.b2z3J2g3I3K3G.d2z3H3I2+3a.d2z3H3I2+2e3d.d2z3H3I2+2e3d1"
    "+2J.d2z3H3I2+2e3d2J1+.d2z3H3I2+2e3d2h2f.d2z2+3G.d2z2+3G2g.d2z2+3G2g2M2h.d2z2+3G2g3I2e.d2z2+3G2g3"
    "c3J.d2z2+2g2N.d2z2+2g2N3Z2~.d2z2+2g2N2h2f.d2z2+2g2N2~2L.d2z2+3I2e.d2z2+3I2e3G3F.d2z2+3I2e3H3J.d2"
    "z2+3I2e3d3G.d2z3I2+.d2z3I2e2g2J.d2z3I2e2g2J3c.d2z3I2e2g2J3c2M2L.d2z3I2e2g2J3c2+2~.d2z3I2e2g2J3c3"
    "w3b.d2z3I2e2g2+2~.d2z3I2e2g2+2~3u2i.d2z3I2e2g2+2~2L3b.d2z3I2e2g2+2~3b3H.d2z3I2e2g3c2~.d2z3I2e2g3"
    "c2~3u3K.d2z3I2e2g3c2~2L2i.d2z3I2e2g3c2~3b3H.d2z3I2y2x.d2z3I2y2x3G3a.d2z3I2y2x2+3b.d2z3I2y2x2~2+."
    "d2z3I2~30.d2z3I2~302y2+.d2z3I2~303J2h.d2z3I2~303K2g.d2z2~3H.d2z2~2f3H.d2z2~2f3H2L3I.d2z2~2f3H2+3"
    "J.d2z2~2f3H3I2e.d2z2~3H3b.d2z2~3H3b3u3I.d2z2~3H3b3I3J.d2z2~3H3b2i3I.d2z2~3b2f.d2z2~3b2f3v3J.d2z2"
    "~3b2f3I3d.d2z2~3b2f3d3e.d2z3J2+.d2z3J2y2w.d2z3J2y2w3G3a.d2z3J2y2w2+2~.d2z3J2y2w2~2+.d2z3J3G2g.d2"
    "z3J3G2g3s2+.d2z3J3G2g3H2f.d2z3J3G2g3I2e.d2z3J2g2N.d2z3J2g2N2h2i.d2z3J2g2N2~2L.d2z3J2g2N3d2~"
)


def _read_book():
    """The lookup table of the opening book from its compact text."""
    table = {}
    for item in _BOOK_TEXT.split("."):
        size, renju = _BOOK_SIZE[item[0]]
        cells = [_BOOK_SIGNS.find(item[i]) * 64 + _BOOK_SIGNS.find(item[i + 1])
                 for i in range(1, len(item), 2)]
        history = []
        colour = 1
        for p in cells[:-1]:
            history.append((p, colour))
            colour = 3 - colour
        table[(size, int(renju)) + tuple(history)] = cells[-1]
    return table


BOOK = _read_book()
# --- end of the opening book ---


class Abort(Exception):
    """Raised when the time budget of a move is used up."""


NODES = 0
DEADLINE = 0.0
RBEST = -1
RSCORE = -INF
RDEPTH = 0
ME = 1

# Clock.  The referee allows 1 s per move and a 30 s bank for a player's own
# thinking, and it measures a move from the interpreter's start.  That start
# is not visible from inside, so half a second of it is counted as spent.
CAP = 0.80
BANK_KEEP = 27.0
START_COST = 0.5
# Share of a move's time that the hunt for a win by threats may take, by
# which the guard over the candidate moves has to be done, how many of them
# it looks at, and the share each one of them may take.
ATTACK = 0.40
GUARD = 0.75
GUARD_N = 8
PIECE = 0.06
SPENT = [0.0]
TURNS = [0]


def _budget():
    """Seconds this move may take: the cap, or half of what is left, so that
    a long game can never run out of its bank."""
    avail = BANK_KEEP - START_COST - SPENT[0]
    return min(CAP, max(0.01, avail * 0.5))


def _note(text):
    """A line on stderr for the referee's report; nothing turns on it."""
    try:
        sys.stderr.write(text)
    except OSError:
        pass


def quiet(s, alpha, beta, ply):
    """Leaf of the search: no five is pending and ``s`` has no straight four."""
    o = 3 - s
    if s == 1:
        s1, s33, s43 = SETB[L_FOUR], SETB[L_33], SETB[L_43]
        o44 = SETW[L_44]
        o1, o43 = SETW[L_FOUR], SETW[L_43]
    else:
        s1, s33, s43 = SETW[L_FOUR], SETW[L_33], SETW[L_43]
        o44 = SETB[L_44]
        o1, o43 = SETB[L_FOUR], SETB[L_43]
    if o44:
        # The opponent makes a straight four next move unless it is stopped,
        # so only the cells that stop it are worth looking at, plus fours of
        # one's own that gain a move.
        moves = blocks(s)
        if s43 or s1:
            moves = moves + list(s43) + list(s1)
        if not moves:
            return ply + 3 - WIN
        best = -INF
        for m in moves:
            make(m, s)
            v = -ab(o, -1, -beta, -alpha, ply + 1)
            unmake(m, s)
            if v > best:
                best = v
            if v > alpha:
                alpha = v
            if alpha >= beta:
                break
        return best
    best = TOT[s - 1] - TOT[2 - s]
    if ply >= MAXPLY:
        return best
    if s1 or s43:
        # A chain of fours wins whatever the opponent holds.
        if _vcf(s, 2):
            return WIN - ply - 6
    if ply + 2 < MAXPLY and (s43 or s33) and _vct(s, 1, 30):
        # A double threat that survives every block and every counter-four.
        return WIN - ply - 8
    if OVC and (o1 or o43) and _vcf(o, 2):
        # The opponent's chain of fours is one move away unless this side
        # does something about it now; that is worth less than a lost game
        # and more than any quiet position.
        best -= OVC
    return best


def ab(s, depth, alpha, beta, ply):
    """Negamax with alpha-beta: value of the position for ``s``, to move."""
    global NODES
    NODES += 1
    if time.monotonic() > DEADLINE:
        raise Abort
    o = 3 - s
    if s == 1:
        s5, s1, s43, s44 = SETB[L_FIVE], SETB[L_FOUR], SETB[L_43], SETB[L_44]
        o5, o44 = SETW[L_FIVE], SETW[L_44]
    else:
        s5, s1, s43, s44 = SETW[L_FIVE], SETW[L_FOUR], SETW[L_43], SETW[L_44]
        o5, o44 = SETB[L_FIVE], SETB[L_44]
    if s5:
        return WIN - ply
    if len(o5) > 1:
        return ply + 1 - WIN
    if o5:
        # Only the block is left, whatever else is on offer; it costs no depth.
        m = next(iter(o5))
        if s == 1 and RENJU and not _black_ok(m):
            return ply + 1 - WIN
        make(m, s)
        v = -ab(o, depth, -beta, -alpha, ply + 1)
        unmake(m, s)
        return v
    if s44:
        return WIN - ply - 2
    if depth <= 0 or ply >= MAXPLY:
        return quiet(s, alpha, beta, ply)
    # The same position often turns up along different orders of the same
    # forcing moves; remember what it was worth and which move was best.
    key = (HASH[0] << 1) | s
    hit = TT.get(key)
    if hit is not None and hit[0] >= depth:
        sc = hit[2]
        if sc > WIN - 1000:
            sc -= ply
        elif sc < 1000 - WIN:
            sc += ply
        flag = hit[1]
        if flag == 0 or (flag == 1 and sc >= beta) or (flag == 2 and sc <= alpha):
            return sc
    dd = depth - 1
    if o44:
        # The opponent threatens a straight four: win by fours, or stop it,
        # with a four of one's own as a way to gain a move.
        if (s1 or s43) and _vcf(s, 4):
            TT[key] = (depth + 7, 1, WIN - 4, -1)
            return WIN - ply - 4
        moves = blocks(s)
        if s43 or s1:
            moves = moves + list(s43) + list(s1)
        if not moves:
            return ply + 3 - WIN
    else:
        moves = gen(s, BRANCH[ply] if ply < 6 else 4)
    if hit is not None and hit[3] in moves:
        moves.remove(hit[3])
        moves.insert(0, hit[3])
    best = -INF
    first = True
    best_move = -1
    start = alpha
    for m in moves:
        make(m, s)
        if first:
            first = False
            v = -ab(o, dd, -beta, -alpha, ply + 1)
        else:
            # A later move is first asked whether it can beat alpha at all.
            v = -ab(o, dd, -alpha - 1, -alpha, ply + 1)
            if alpha < v < beta:
                v = -ab(o, dd, -beta, -alpha, ply + 1)
        unmake(m, s)
        if v > best:
            best = v
            best_move = m
        if v > alpha:
            alpha = v
        if alpha >= beta:
            break
    sc = best
    if sc > WIN - 1000:
        sc += ply
    elif sc < 1000 - WIN:
        sc -= ply
    TT[key] = (depth, 1 if best >= beta else (0 if best > start else 2), sc, best_move)
    return best


def root(moves, depth):
    """Search every root move to ``depth``; the best is kept in RBEST."""
    global RBEST, RSCORE
    o = 3 - ME
    alpha = -INF
    first = True
    for m in moves:
        make(m, ME)
        if first:
            first = False
            v = -ab(o, depth - 1, -INF, INF, 1)
        else:
            v = -ab(o, depth - 1, -alpha - 1, -alpha, 1)
            if v > alpha:
                v = -ab(o, depth - 1, -INF, -alpha, 1)
        unmake(m, ME)
        if v > alpha:
            alpha = v
            RBEST = m
            RSCORE = v


def _quick(kind, began):
    """A move that needs no search: charge its time and say which kind it was."""
    took = time.monotonic() - began
    SPENT[0] += took
    _note("k=%s t=%.2f\n" % (kind, took))


def _hunt(s, until, depths):
    """Deepen the threat search for ``s`` while ``until`` allows.

    Returns the depth of the last round searched to the end, whether a win
    was proven there, and how long every round took.  TMOVE then holds the
    first threat.  A round the clock cuts short counts as not searched, and
    a further round is only started when the last one leaves time for one
    of its own length.
    """
    global DEADLINE
    won = False
    done = 0
    trace = []
    for depth in depths:
        began = time.monotonic()
        DEADLINE = until
        try:
            won = _vct(s, depth, 0, True)
        except Abort:
            trace.append("%d*:%.2f" % (depth, time.monotonic() - began))
            break
        took = time.monotonic() - began
        done = depth
        trace.append("%d:%.2f" % (depth, took))
        if won or time.monotonic() + took > until:
            break
    return won, done, ",".join(trace)


def choose():
    """Search the position and return the cell ME plays."""
    global NODES, DEADLINE, RBEST, RSCORE, RDEPTH
    began = time.monotonic()
    s = ME
    if s == 1:
        s5, s44 = SETB[L_FIVE], SETB[L_44]
        o5 = SETW[L_FIVE]
    else:
        s5, s44 = SETW[L_FIVE], SETW[L_44]
        o5 = SETB[L_FIVE]
    if s5:
        _quick("five", began)
        return next(iter(s5))
    if o5:
        # Two five points cannot both be blocked; take the first legal one.
        for m in o5:
            if not (RENJU and s == 1) or _black_ok(m):
                _quick("block", began)
                return m
    elif s44:
        for m in s44:
            if not (RENJU and s == 1) or _black_ok(m):
                _quick("four", began)
                return m
    if RENJU and RISK:
        # A level that rests on the formal test is only redone when a stone
        # lands on one of its lines, so it may lag a stone: settle the cells
        # before the search, whoever is to move.
        for p in tuple(RISK):
            if not board[p]:
                _settle(p)
    # The first moves of the league's six openings were searched offline.
    hit = BOOK.get((N, int(RENJU)) + tuple(HIST))
    if (hit is not None and 0 <= hit < TOTAL and not board[hit]
            and not (RENJU and s == 1 and not _black_ok(hit))):
        _quick("book", began)
        return hit
    moves = gen(s, ROOT_K)
    if not moves:
        c = (N // 2) * N + N // 2
        return c if not board[c] else board.index(0)
    now = time.monotonic()
    limit = _budget()
    end = now + limit
    DEADLINE = end
    NODES = 0
    # The caches are keyed by position, so what the last move learned is
    # still true for this one; they are only dropped when they grow large.
    if len(TT) + len(TRC) + len(VC) > 400000:
        TT.clear()
        TRC.clear()
        VC.clear()
    RBEST = moves[0]
    RSCORE = -INF
    RDEPTH = 0
    mine = SETB if s == 1 else SETW
    # What the note of this move is made of: the rounds of the hunt for a
    # win by threats, the moves the guard looked at and found losing, the
    # time of the checks before the search and the time of every round of it.
    check = 0.0
    rounds = []
    hunt = "-"
    looked = [0, 0]
    depth = 0
    round_began = now
    try:
        # A win by threats needs no search.
        if mine[L_43] or mine[L_33] or mine[L_THREE] or mine[L_FOUR]:
            TMOVE[0] = -1
            won, done, hunt = _hunt(s, now + limit * ATTACK, (2, 4, 6, 8))
            first = TMOVE[0]
            if won and not 0 <= first < TOTAL:
                # The position was met before, in the guard of the last move;
                # its win is remembered but not how it starts.  The search for
                # it has what is left of the hunt's share of the time.
                TRC.pop((HASH[0] << 2) | s - 1, None)
                try:
                    _vct(s, done, 0, True)
                except Abort:
                    pass
                first = TMOVE[0]
            DEADLINE = end
            if (won and 0 <= first < TOTAL and not board[first]
                    and not (RENJU and s == 1 and not _black_ok(first))):
                took = time.monotonic() - now
                SPENT[0] += took
                _note("k=threat t=%.2f d=%d\n" % (took, done))
                return first
        # A quiet move that lets the opponent win by threats is only worth
        # playing when nothing else is left.  A run that the clock cuts
        # proves nothing: such a move is kept, because nothing was shown
        # against it.
        lost = {}
        stop = now + limit * GUARD
        for m in moves[:GUARD_N]:
            if time.monotonic() > stop:
                break
            make(m, s)
            try:
                if not mine[L_FIVE]:
                    # Only a four of one's own has to be answered before any
                    # attack of the opponent can start: a three does not force
                    # a reply when the other side is already threatening
                    # something faster.
                    looked[0] += 1
                    won, done, _ = _hunt(3 - s, min(time.monotonic() + limit * PIECE, stop), (2, 4, 6))
                    if won:
                        lost[m] = done
            finally:
                unmake(m, s)
        DEADLINE = end
        if lost:
            looked[1] = len(lost)
            rest = [m for m in moves if m not in lost]
            if not rest:
                # Every move looked at loses: keep the ones that hold out
                # longest, they make the opponent find the most.
                longest = max(lost.values())
                rest = [m for m in moves if lost.get(m, 0) >= longest]
            moves = rest
            RBEST = moves[0]
        check = time.monotonic() - now
        for depth in range(2, MAXD + 1, 2):
            round_began = time.monotonic()
            root(moves, depth)
            rounds.append("%d:%.2f" % (depth, time.monotonic() - round_began))
            RDEPTH = depth
            moves = [RBEST] + [m for m in moves if m != RBEST]
            if WIN - 1000 <= RSCORE or RSCORE <= 1000 - WIN:
                break
            last = time.monotonic() - round_began
            # Early in the game the whole budget goes into the search, even
            # into a round that may not finish: the best move so far is then
            # looked at more deeply.  Once a good part of the bank is spent,
            # only a round that is likely to finish is started.
            if SPENT[0] > 16.0 and limit - last - began + now < 3.0 * last:
                break
    except Abort:
        # The search stopped inside the tree; put the position back.
        _rebuild()
        if depth:
            rounds.append("%d*:%.2f" % (depth, time.monotonic() - round_began))
    took = time.monotonic() - now
    SPENT[0] += took
    _note("t=%.2f d=%d n=%d s=%d b=%.1f c=%.2f it=%s a=%s g=%d/%d\n" % (
        took, RDEPTH, NODES, RSCORE, SPENT[0], check, ",".join(rounds), hunt,
        looked[1], looked[0]))
    if RENJU and s == 1:
        # A stored level may lag a stone behind, so the move is checked once
        # more against the board as it stands.
        for m in [RBEST] + moves:
            if not board[m] and _black_ok(m):
                return m
        return _any_legal()
    return RBEST


def _put(x, y, colour):
    """Apply a move read from the referee, ignoring anything unplayable."""
    if 0 <= x < N and 0 <= y < N and not board[y * N + x]:
        p = y * N + x
        make(p, colour)
        HIST.append((p, colour))


def _any_legal():
    """A move that is always available: the first playable cell in order."""
    for p in range(TOTAL):
        if not board[p] and not (RENJU and ME == 1 and not _black_ok(p)):
            return p
    return -1


def main():
    global ME
    gc.disable()
    stdin = sys.stdin
    first = stdin.readline().split()
    if len(first) < 4 or first[0] != "start":
        return
    ME = 1 if first[1] == "black" else 2
    try:
        setup(int(first[2]), first[3] == "renju")
    except (ValueError, IndexError):
        return
    SPENT[0] = time.monotonic() - T0
    parts = stdin.readline().split()
    if parts and parts[0] == "opening":
        try:
            for i in range(1, len(parts) - 1, 2):
                _put(int(parts[i]), int(parts[i + 1]), 1 if ((i - 1) // 2) % 2 == 0 else 2)
        except ValueError:
            return
    while True:
        line = stdin.readline()
        if not line:
            return
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "EOF":
            return
        try:
            x, y = int(parts[0]), int(parts[1])
        except (ValueError, IndexError):
            return
        if x >= 0:
            _put(x, y, 3 - ME)
        TURNS[0] += 1
        try:
            cell = choose()
        except Exception:  # noqa: BLE001 - never leave the referee without a move
            _rebuild()
            cell = -1
        if cell < 0 or cell >= TOTAL or board[cell] or (RENJU and ME == 1 and not _black_ok(cell)):
            cell = _any_legal()
        if cell < 0:
            return
        make(cell, ME)
        HIST.append((cell, ME))
        sys.stdout.write("%d %d\n" % (cell % N, cell // N))
        sys.stdout.flush()


if __name__ == "__main__":
    main()
