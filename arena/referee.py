"""The referee: drives two player processes through one game.

The referee owns the board, the clocks and the verdict.  Players only ever see
a stream of opponent moves on stdin and answer with their own move on stdout;
neither player can read the other's source, so a match is a pure black box.
"""

from __future__ import annotations

import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field

from arena.board import BLACK, COLOR_NAMES, WHITE, Board, IllegalMove, opponent
from arena.protocol import (
    FIRST_MOVE,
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
            "duration_ms": self.duration_ms,
            "moves": [m.to_dict() for m in self.moves],
        }


def play_game(
    black: PlayerSource, white: PlayerSource, sandbox: Sandbox
) -> GameResult:
    """Play a single game and return its verdict.  Never raises on player faults."""
    started = time.monotonic()
    board = Board()
    moves: list[Move] = []
    channels: dict[int, _Channel] = {
        BLACK: _Channel(sandbox.spawn(black)),
        WHITE: _Channel(sandbox.spawn(white)),
    }
    # Each side owns a bank and only its own moves are charged to it.  A shared
    # clock would make the verdict depend on whose turn it happened to be.
    bank = {BLACK: PLAYER_TIME_MS / 1000.0, WHITE: PLAYER_TIME_MS / 1000.0}

    try:
        for color in (BLACK, WHITE):
            channels[color].send(start_line(COLOR_NAMES[color]))

        turn = BLACK
        last = FIRST_MOVE
        opened = {BLACK: False, WHITE: False}
        while True:
            channel = channels[turn]
            if bank[turn] <= 0:
                return _verdict(
                    black, white, COLOR_NAMES[opponent(turn)], moves, REASON_TIMEOUT, started
                )
            if not channel.send(last):
                return _verdict(
                    black, white, COLOR_NAMES[opponent(turn)], moves, REASON_CRASH, started
                )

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
                    return _verdict(black, white, None, moves, REASON_INFRA, started)
                return _verdict(
                    black, white, COLOR_NAMES[opponent(turn)], moves, REASON_TIMEOUT, started
                )
            if raw is _OVERLONG:
                return _verdict(
                    black, white, COLOR_NAMES[opponent(turn)], moves, REASON_PROTOCOL, started
                )
            if raw is _EOF:
                return _verdict(
                    black, white, COLOR_NAMES[opponent(turn)], moves, REASON_CRASH, started
                )

            parsed = parse_move(raw)  # type: ignore[arg-type]
            if parsed is None:
                return _verdict(
                    black, white, COLOR_NAMES[opponent(turn)], moves, REASON_PROTOCOL, started
                )

            x, y = parsed
            try:
                board.place(x, y, turn)
            except IllegalMove:
                return _verdict(
                    black, white, COLOR_NAMES[opponent(turn)], moves, REASON_ILLEGAL, started
                )

            moves.append(Move(turn, x, y))
            if board.wins(x, y):
                return _verdict(
                    black, white, COLOR_NAMES[turn], moves, REASON_FIVE, started
                )
            if board.full():
                return _verdict(black, white, None, moves, REASON_DRAW, started)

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
) -> GameResult:
    return GameResult(
        black=black.label,
        white=white.label,
        winner=winner,
        reason=reason,
        moves=list(moves),
        duration_ms=int((time.monotonic() - started) * 1000),
    )


def play_series(
    challenger: PlayerSource, opponent_: PlayerSource, sandbox: Sandbox, games: int = 2
) -> list[GameResult]:
    """Play ``games`` games alternating colours so neither side keeps first move.

    A game lost to a sandbox that never came up is replayed once.  Kept in the
    list even if the replay fails too: dropping it would shift the colours of
    every later game.
    """
    results: list[GameResult] = []
    for index in range(games):
        first, second = (
            (challenger, opponent_) if index % 2 == 0 else (opponent_, challenger)
        )
        result = play_game(first, second, sandbox)
        if result.reason == REASON_INFRA:
            result = play_game(first, second, sandbox)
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
