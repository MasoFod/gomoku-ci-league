"""Wire protocol between the referee and a player process.

Transport: UTF-8, line-oriented, over stdin/stdout.  One exchange per turn.

    judge -> player    start <black|white> <size> <free|renju>
                                               sent once, immediately after launch
    judge -> player    opening <x y> ...       stones already on the board, in
                                               move order, black first; the word
                                               alone when there are none
    judge -> player    -1 -1                   you are to move and none of the
                                               opponent's moves is unseen
    judge -> player    <x> <y>                 opponent's most recent move
    player -> judge    <x> <y>                 your move, 0-indexed, within 0..size-1
    judge -> player    EOF                     game over, exit with status 0

Rules.  The board is 15x15 or 20x20 and black moves first; a full board with no
winner is a draw.

* ``free``: five *or more* in a row wins for either colour; nothing is forbidden.
* ``renju``: black wins with exactly five and loses on a forbidden move -- six or
  more in a row, a second four, or a second open three.  White wins with five or
  more, an overline included.

Every game begins from a short opening that the referee places itself, so that
two deterministic programs do not replay the same board ten times.  The stones
are announced in one ``opening`` line right after ``start``; colours follow move
order, because the opening is a prefix of the game.  Both players know the same
position before either of them is asked to move.

A player loses immediately when it:

  * emits anything that is not exactly two decimal integers,
  * emits a single line longer than MAX_OUTPUT_BYTES (it is never truncated:
    the referee must not buffer unbounded player output),
  * plays outside the board or on an occupied intersection,
  * takes longer than STEP_TIMEOUT_MS for one move,
  * runs out of its own PLAYER_TIME_MS bank,
  * exits or closes stdout before the referee is done.

Writes to stderr are discarded and never affect the outcome.  The referee
restarts a fresh process for every game, so players must not depend on
cross-game state.
"""

from __future__ import annotations

import re

STEP_TIMEOUT_MS = 1_000
# Container start-up costs a few hundred milliseconds.  The very first move of
# each player gets a wider window so that machine load cannot decide a game.  A
# miss inside that window is replayed instead of scored, so boot time can never
# lose a game; whatever the first move actually costs is still charged to the
# player's bank, because the program did spend it.
STARTUP_TIMEOUT_MS = 5_000
# Per-player bank.  Only a player's own thinking time is charged to it, so a
# slow opponent can never cost the other side the game, and two 30s banks keep
# the same 60s ceiling on a game that the old shared clock enforced.
PLAYER_TIME_MS = 30_000
MAX_OUTPUT_BYTES = 4_096

FIRST_MOVE = "-1 -1"

REASON_TIMEOUT = "timeout"
REASON_ILLEGAL = "illegal_move"
REASON_PROTOCOL = "protocol_violation"
REASON_CRASH = "process_exit"
# The player missed the wide first-move window, which also covers container
# start-up.  That is not attributable to the program, so such a game is replayed
# and never scored.
REASON_INFRA = "infrastructure_timeout"

# Shown on the pull request when a match produced no playable result, so the
# author knows a replay is worthwhile rather than a fix.
INFRA_MESSAGE = (
    "the sandbox did not start in time, so this result is not attributable to "
    "either player; it was not scored. Push again to replay."
)
REASON_FIVE = "five_in_a_row"
REASON_DRAW = "board_full"
# Renju only: black broke a restriction and loses on the spot.  The three kinds
# are kept apart because the pull request comment is where a player learns which
# rule it walked into.
REASON_OVERLINE = "forbidden_overline"
REASON_DOUBLE_FOUR = "forbidden_double_four"
REASON_DOUBLE_THREE = "forbidden_double_three"
FORBIDDEN_REASONS = {
    "overline": REASON_OVERLINE,
    "double_four": REASON_DOUBLE_FOUR,
    "double_three": REASON_DOUBLE_THREE,
}


def start_line(color_name: str, size: int = 15, renju: bool = False) -> str:
    """`start black 15 free` -- colour, board size and rule set in one line."""
    return f"start {color_name} {size} {'renju' if renju else 'free'}"


def move_line(x: int, y: int) -> str:
    return f"{x} {y}"


def opening_line(stones: tuple[tuple[int, int], ...] | list[tuple[int, int]]) -> str:
    """One line announcing the stones already placed, in move order.

    No colour is transmitted: the opening is a prefix of the game, so the first
    stone is black, the second white, and so on.  The line is sent even when the
    opening is empty, so that every player reads the same number of lines.
    """
    return " ".join(["opening"] + [f"{x} {y}" for x, y in stones])


# "Exactly two decimal integers" is part of the contract, so the parser is a
# regex rather than ``int()``: ``int`` also accepts underscores (``1_0``) and
# non-ASCII digits (``٥``), which would let a player emit something the README
# says is a protocol violation and still be understood.
_MOVE_PATTERN = re.compile(r"([0-9]{1,3})[ \t]+([0-9]{1,3})")


def parse_move(raw: str) -> tuple[int, int] | None:
    """Parse one ``<x> <y>`` line, returning None when the format is invalid."""
    if len(raw.encode("utf-8", "replace")) > MAX_OUTPUT_BYTES:
        return None
    match = _MOVE_PATTERN.fullmatch(raw.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))
