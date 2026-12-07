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
  * plays outside the board or on an occupied intersection,
  * takes longer than STEP_TIMEOUT_MS for one move (STARTUP_TIMEOUT_MS for the
    very first move, to absorb container start-up),
  * exits or closes stdout before the referee is done.

Writes to stderr are discarded and never affect the outcome.  The referee
restarts a fresh process for every game, so players must not depend on
cross-game state.
"""

from __future__ import annotations

STEP_TIMEOUT_MS = 1_000
# Container start-up costs a few hundred milliseconds.  The very first move of
# each player gets a wider window so that machine load cannot decide a game.
STARTUP_TIMEOUT_MS = 5_000
GAME_TIMEOUT_MS = 60_000
MAX_OUTPUT_BYTES = 4_096

FIRST_MOVE = "-1 -1"

REASON_TIMEOUT = "timeout"
REASON_ILLEGAL = "illegal_move"
REASON_PROTOCOL = "protocol_violation"
REASON_CRASH = "process_exit"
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
