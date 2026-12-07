"""The referee: drives two player processes through one game.

The referee owns the board, the clocks and the verdict.  Players only ever see
a stream of opponent moves on stdin and answer with their own move on stdout;
neither player can read the other's source, so a match is a pure black box.

The referee also places the opening (see :mod:`arena.openings`) before either
side moves, and announces it to both, along with the board size and rule set
the game is played under (see :mod:`arena.variants`).
"""

from __future__ import annotations

import queue
import random
import subprocess
import threading
import time
from dataclasses import dataclass, field

from arena import openings, variants
from arena.board import BLACK, COLOR_NAMES, WHITE, Board, IllegalMove, opponent
from arena.protocol import (
    FIRST_MOVE,
    FORBIDDEN_REASONS,
    MAX_OUTPUT_BYTES,
    PLAYER_TIME_MS,
    REASON_CRASH,
    REASON_DRAW,
    REASON_FIVE,
    REASON_ILLEGAL,
    REASON_INFRA,
    REASON_PROTOCOL,
    REASON_TIMEOUT,
    STARTUP_TIMEOUT_MS,
    STEP_TIMEOUT_MS,
    move_line,
    opening_line,
    parse_move,
    start_line,
)
from arena.sandbox import PlayerSource, Sandbox

_TIMEOUT = object()
_EOF = object()
_OVERLONG = object()


_QUEUE_DEPTH = 8


class _Channel:
    """A bounded, non-blocking line pipe over one player's stdin/stdout.

    The queue is deliberately small: a player that floods stdout must not be
    able to grow the referee's memory.  Extra lines are dropped, which only ever
    hurts the flooding player (it loses on a protocol violation).

    Reads are size-bounded too.  Iterating ``proc.stdout`` would buffer a whole
    line in the referee before any limit could be applied, so a player writing a
    gigabyte without a newline would OOM the judge instead of losing.
    """

    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self._lines: queue.Queue = queue.Queue(maxsize=_QUEUE_DEPTH)
        threading.Thread(target=self._pump, daemon=True).start()

    def _offer(self, item: object) -> bool:
        try:
            self._lines.put_nowait(item)
            return True
        except queue.Full:
            return False

    def _pump(self) -> None:
        stdout = self.proc.stdout
        try:
            while True:
                line = stdout.readline(MAX_OUTPUT_BYTES + 1)
                if not line:
                    break
                # readline(size) stops at the limit without a newline: the line
                # is over budget, and truncating it would let a player smuggle
                # arbitrary output past the size check.
                if len(line) > MAX_OUTPUT_BYTES and not line.endswith("\n"):
                    self._offer(_OVERLONG)
                    return
                if not self._offer(line):
                    continue  # drop the surplus line
        except (ValueError, OSError):
            pass
        finally:
            # Make room for the EOF sentinel by discarding a queued line.
            while not self._offer(_EOF):
                try:
                    self._lines.get_nowait()
                except queue.Empty:
                    break

    def send(self, line: str) -> bool:
        stdin = self.proc.stdin
        if stdin is None or stdin.closed:
            return False
        try:
            stdin.write(line + "\n")
            stdin.flush()
            return True
        except (BrokenPipeError, ValueError, OSError):
            return False

    def read(self, timeout_s: float) -> str | object:
        try:
            return self._lines.get(timeout=max(timeout_s, 0.001))
        except queue.Empty:
            return _TIMEOUT

    def close(self, grace_s: float = 0.5) -> None:
        if self.proc.stdin is not None and not self.proc.stdin.closed:
            try:
                self.proc.stdin.close()
            except (ValueError, OSError):
                pass
        try:
            self.proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
        if self.proc.stdout is not None:
            try:
                self.proc.stdout.close()
            except (ValueError, OSError):
                pass


@dataclass(frozen=True)
class Move:
    color: int
    x: int
    y: int

    def to_dict(self) -> dict:
        return {"color": COLOR_NAMES[self.color], "x": self.x, "y": self.y}


@dataclass
class GameResult:
    black: str
    white: str
    winner: str | None  # "black" / "white" / None for a draw
    reason: str
    variant: str = variants.DEFAULT_VARIANT
    # Stones the referee placed before either side moved.  ``moves`` holds only
    # what the players chose, so a complete replay is ``opening + moves``.
    opening: list[Move] = field(default_factory=list)
    moves: list[Move] = field(default_factory=list)
    duration_ms: int = 0

    @property
    def loser(self) -> str | None:
        if self.winner == "black":
            return self.white
        if self.winner == "white":
            return self.black
        return None

    def to_dict(self) -> dict:
        return {
            "black": self.black,
            "white": self.white,
            "winner": self.winner,
            "reason": self.reason,
            "variant": self.variant,
            "duration_ms": self.duration_ms,
            "opening": [m.to_dict() for m in self.opening],
            "moves": [m.to_dict() for m in self.moves],
        }


def play_game(
    black: PlayerSource,
    white: PlayerSource,
    sandbox: Sandbox,
    opening: tuple[tuple[int, int], ...] = (),
    variant: variants.Variant | None = None,
) -> GameResult:
    """Play a single game and return its verdict.  Never raises on player faults.

    ``opening`` are the stones the referee places before either side moves (see
    :mod:`arena.openings`).  Both players are told the same position in one
    line, so neither has to infer what is already on the board.  ``variant``
    selects the board size and rule set; it defaults to 15x15 free-style.
    """
    rules = variant or variants.get(variants.DEFAULT_VARIANT)
    openings.validate(opening, rules.size)
    started = time.monotonic()
    board = Board(rules.size, rules.renju)
    opening_moves = [
        Move(BLACK if index % 2 == 0 else WHITE, x, y)
        for index, (x, y) in enumerate(opening)
    ]
    for move in opening_moves:
        board.place(move.x, move.y, move.color)
    moves: list[Move] = []
    channels: dict[int, _Channel] = {
        BLACK: _Channel(sandbox.spawn(black)),
        WHITE: _Channel(sandbox.spawn(white)),
    }
    # Each side owns a bank and only its own moves are charged to it.  A shared
    # clock would make the verdict depend on whose turn it happened to be.
    bank = {BLACK: PLAYER_TIME_MS / 1000.0, WHITE: PLAYER_TIME_MS / 1000.0}

    def finish(winner: str | None, reason: str) -> GameResult:
        return _verdict(
            black,
            white,
            winner,
            moves,
            reason,
            started,
            opening_moves,
            rules.key,
        )

    try:
        for color in (BLACK, WHITE):
            channel = channels[color]
            if not channel.send(
                start_line(COLOR_NAMES[color], rules.size, rules.renju)
            ) or not channel.send(opening_line(opening)):
                return finish(COLOR_NAMES[opponent(color)], REASON_CRASH)

        turn = BLACK
        last = FIRST_MOVE
        opened = {BLACK: False, WHITE: False}
        while True:
            channel = channels[turn]
            if bank[turn] <= 0:
                return finish(COLOR_NAMES[opponent(turn)], REASON_TIMEOUT)
            if not channel.send(last):
                return finish(COLOR_NAMES[opponent(turn)], REASON_CRASH)

            startup = not opened[turn]
            window_ms = STARTUP_TIMEOUT_MS if startup else STEP_TIMEOUT_MS
            began = time.monotonic()
            raw = channel.read(min(window_ms / 1000.0, bank[turn]))
            bank[turn] -= time.monotonic() - began
            opened[turn] = True

            if raw is _TIMEOUT:
                if startup:
                    # The wide first-move window also absorbs container boot.  A
                    # miss here cannot be attributed to the program, so the game
                    # is replayed rather than scored.
                    return finish(None, REASON_INFRA)
                return finish(COLOR_NAMES[opponent(turn)], REASON_TIMEOUT)
            if raw is _OVERLONG:
                return finish(COLOR_NAMES[opponent(turn)], REASON_PROTOCOL)
            if raw is _EOF:
                return finish(COLOR_NAMES[opponent(turn)], REASON_CRASH)

            parsed = parse_move(raw)  # type: ignore[arg-type]
            if parsed is None:
                return finish(COLOR_NAMES[opponent(turn)], REASON_PROTOCOL)

            x, y = parsed
            try:
                board.place(x, y, turn)
            except IllegalMove:
                return finish(COLOR_NAMES[opponent(turn)], REASON_ILLEGAL)

            moves.append(Move(turn, x, y))
            if board.wins(x, y):
                return finish(COLOR_NAMES[turn], REASON_FIVE)
            # Renju only: a five has already been given its chance above, so a
            # stone that is still forbidden loses for the player who placed it.
            forbidden = board.forbidden(x, y)
            if forbidden is not None:
                return finish(COLOR_NAMES[opponent(turn)], FORBIDDEN_REASONS[forbidden])
            if board.full():
                return finish(None, REASON_DRAW)

            last = move_line(x, y)
            turn = opponent(turn)
    finally:
        for channel in channels.values():
            channel.close()
            # Killing the docker client does not stop the container, so every
            # finished game reaps its own sandboxes.  Waiting until the whole
            # series ends would let a hung player hold a core for a whole
            # tournament.
            sandbox.release(channel.proc)


def _verdict(
    black: PlayerSource,
    white: PlayerSource,
    winner: str | None,
    moves: list[Move],
    reason: str,
    started: float,
    opening: list[Move],
    variant: str,
) -> GameResult:
    return GameResult(
        black=black.label,
        white=white.label,
        winner=winner,
        reason=reason,
        variant=variant,
        opening=list(opening),
        moves=list(moves),
        duration_ms=int((time.monotonic() - started) * 1000),
    )


def play_series(
    challenger: PlayerSource,
    opponent_: PlayerSource,
    sandbox: Sandbox,
    games: int = 2,
    rng: random.Random | None = None,
    variant: variants.Variant | None = None,
) -> list[GameResult]:
    """Play ``games`` games alternating colours so neither side keeps first move.

    Consecutive games share one opening while the colours swap, so each drawn
    position is faced once from each side and whatever edge it carries lands on
    both players.  ``rng`` only fixes the draw; pass one to replay a series.

    A game lost to a sandbox that never came up is replayed once, from the same
    opening.  Kept in the list even if the replay fails too: dropping it would
    shift the colours of every later game.
    """
    rules = variant or variants.get(variants.DEFAULT_VARIANT)
    results: list[GameResult] = []
    positions = openings.plan(games, rules.size, rng)
    for index in range(games):
        first, second = (
            (challenger, opponent_) if index % 2 == 0 else (opponent_, challenger)
        )
        opening = positions[index]
        result = play_game(first, second, sandbox, opening=opening, variant=rules)
        if result.reason == REASON_INFRA:
            result = play_game(first, second, sandbox, opening=opening, variant=rules)
        results.append(result)
    return results


def has_infrastructure_failure(results: list[GameResult]) -> bool:
    """True when a game could not be played for reasons outside the programs."""
    return any(result.reason == REASON_INFRA for result in results)


def summarise(
    results: list[GameResult], first_is_black: bool = True
) -> tuple[float, int, int]:
    """Return (challenger_score, wins, losses); draws count 0.5.

    The challenger's colour is derived from the game index rather than from
    player labels, which keeps mirror matches (same label on both sides)
    unambiguous.
    """
    score = 0.0
    wins = losses = 0
    for index, result in enumerate(results):
        challenger_side = "black" if (index % 2 == 0) == first_is_black else "white"
        if result.winner is None:
            score += 0.5
        elif result.winner == challenger_side:
            score += 1.0
            wins += 1
        else:
            losses += 1
    return score, wins, losses
