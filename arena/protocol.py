"""Wire protocol between the referee and a player process.

Transport: UTF-8, line-oriented, over stdin/stdout.  One exchange per turn.

    judge -> player    start <black|white>     sent once, immediately after launch
    judge -> player    -1 -1                   you move first (empty board for you)
    judge -> player    <x> <y>                 opponent's most recent move
    player -> judge    <x> <y>                 your move, 0-indexed, within 0..14
    judge -> player    EOF                     game over, exit with status 0

Rules: 15x15, black moves first, five or more in a row wins, no forbidden
moves, a full board is a draw.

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

STEP_TIMEOUT_MS = 1_000
# Container start-up costs a few hundred milliseconds.  The very first move of
# each player gets a wider window so that machine load cannot decide a game; it
# is charged as infrastructure time rather than as a lost game.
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


def start_line(color_name: str) -> str:
    return f"start {color_name}"


def move_line(x: int, y: int) -> str:
    return f"{x} {y}"


def parse_move(raw: str) -> tuple[int, int] | None:
    """Parse one ``<x> <y>`` line, returning None when the format is invalid."""
    if len(raw) > MAX_OUTPUT_BYTES:
        return None
    parts = raw.strip().split()
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None
