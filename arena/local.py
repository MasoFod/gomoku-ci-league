"""Local match runner: the same referee the CI uses, without CI.

    python -m arena.local players/alice/main.py players/bob/main.py
    python -m arena.local A/main.py B/main.py --games 4 --mode docker --quiet
    python -m arena.local A/main.py B/main.py --seed 7   # same openings again
    python -m arena.local A/renju.py B/renju.py --variant renju
"""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

from arena.referee import GameResult, play_series, summarise
from arena.sandbox import DEFAULT_IMAGE, PlayerSource, Sandbox
from arena.variants import DEFAULT_VARIANT, VARIANTS


def _load(path: Path) -> PlayerSource:
    if not path.is_file():
        raise SystemExit(f"player file not found: {path}")
    return PlayerSource(label=path.parent.name or path.stem, code=path.read_text("utf-8"))


def _describe(result: GameResult) -> str:
    if result.winner is None:
        outcome = "draw"
    else:
        outcome = f"{result.winner} wins"
    opening = " ".join(f"{m.x},{m.y}" for m in result.opening) or "none"
    return f"  {result.black} (B) vs {result.white} (W) -> {outcome} [{result.reason}] " \
           f"{len(result.opening) + len(result.moves)} stones, {result.duration_ms} ms, " \
           f"opening {opening}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arena.local", description=__doc__)
    parser.add_argument("first", type=Path, help="challenger program")
    parser.add_argument("second", type=Path, help="opponent program")
    parser.add_argument("--games", type=int, default=2, help="games to play (default 2)")
    parser.add_argument(
        "--mode",
        choices=("local", "docker"),
        default="local",
        help="local uses this interpreter, docker isolates (default local)",
    )
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    parser.add_argument(
        "--variant",
        choices=tuple(VARIANTS),
        default=DEFAULT_VARIANT,
        help="board size and rule set (default main: 15x15 free-style)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="fix the opening draw, so a series can be replayed (default: random)",
    )
    parser.add_argument("--quiet", action="store_true", help="skip per-game verdicts")
    args = parser.parse_args(argv)

    challenger = _load(args.first)
    opponent = _load(args.second)
    rng = random.Random(args.seed) if args.seed is not None else None
    variant = VARIANTS[args.variant]

    with Sandbox(mode=args.mode, image=args.image) as sandbox:
        results = play_series(
            challenger,
            opponent,
            sandbox,
            games=max(1, args.games),
            rng=rng,
            variant=variant,
        )

    if not args.quiet:
        print(f"{len(results)} games, challenger = {challenger.label}")
        for result in results:
            print(_describe(result))

    score, wins, losses = summarise(results)
    draws = len(results) - wins - losses
    print(
        f"score {score:.1f}/{len(results)}  "
        f"(W {wins} / D {draws} / L {losses})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
