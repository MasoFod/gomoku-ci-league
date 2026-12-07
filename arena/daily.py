"""Daily match: validate a pull request, pick an opponent, play two games.

This entry point runs inside the pull-request job, which has no secrets.  It
never checks out the pull request head into the working tree; the challenger's
code is read from a single file path handed in by the workflow, and the trusted
referee plus the opponent pool always come from the base revision.

    python -m arena.daily --author alice \
        --challenger /tmp/challenger/main.py \
        --changed-files changed.txt --commit "$GITHUB_SHA" --output result.json
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

from arena.board import COLOR_NAMES, BLACK
from arena.protocol import INFRA_MESSAGE
from arena.referee import has_infrastructure_failure, play_series, summarise
from arena.sandbox import DEFAULT_IMAGE, PlayerSource, Sandbox
from arena.validate import entry_path, validate

SCHEMA_VERSION = 1
DEFAULT_GAMES = 2


def load_roster(root: Path) -> list[str]:
    """Every directory under players/ that ships a main.py is a registered player."""
    base = root / "players"
    if not base.is_dir():
        return []
    return sorted(
        child.name
        for child in base.iterdir()
        if child.is_dir() and (child / "main.py").is_file()
    )


def match_seed(pr_number: int, commit: str) -> str:
    """Seed for the opponent draw.

    Keyed on the pull request, not the commit: with a commit-keyed seed a player
    could push repeatedly and get a fresh opponent each time, effectively
    choosing who to play.  One PR therefore faces exactly one opponent.
    """
    return f"pr:{pr_number}" if pr_number else f"commit:{commit}"


def pick_opponent(roster: list[str], author: str, seed: str) -> str | None:
    """Deterministically draw an opponent other than the challenger.

    Keeping the draw deterministic makes it reproducible for audits while still
    looking random to players.
    """
    pool = [name for name in roster if name.lower() != author.lower()]
    if not pool:
        return None
    return random.Random(seed).choice(pool)


def build_payload(
    *,
    author: str,
    commit: str,
    base_sha: str,
    opponent: str | None,
    score: float,
    games: list,
    errors: list[str],
    warnings: list[str],
    status: str,
) -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "kind": "daily",
        "status": status,
        "match_key": f"{commit}:{author}:{opponent or 'none'}",
        "challenger": author,
        "opponent": opponent,
        "commit": commit,
        "base_sha": base_sha,
        "first_color": COLOR_NAMES[BLACK],
        "score": score,
        "games": games,
        "errors": errors,
        "warnings": warnings,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def run(args: argparse.Namespace) -> int:
    relatives = [
        line.strip()
        for line in args.changed_files.read_text("utf-8").splitlines()
        if line.strip()
    ]

    entry = entry_path(args.author)
    submitted = args.challenger.read_text("utf-8") if args.challenger.is_file() else None
    overrides = {entry: submitted} if submitted is not None else {}
    warnings, errors = validate(args.root, args.author, relatives, overrides=overrides)

    touches_entry = any(rel.lower() == entry.lower() for rel in relatives)
    if touches_entry and submitted is None:
        errors.append(f"{entry}: the submitted program could not be read")

    def emit(payload: dict, code: int) -> int:
        payload["pr_number"] = args.pr_number
        args.output.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", "utf-8"
        )
        print(json.dumps({k: payload[k] for k in ("status", "score", "errors")}))
        return code

    if errors:
        return emit(
            build_payload(
                author=args.author,
                commit=args.commit,
                base_sha=args.base_sha,
                opponent=None,
                score=0.0,
                games=[],
                errors=errors,
                warnings=warnings,
                status="rejected",
            ),
            1,
        )

    roster = load_roster(args.root)
    seed = match_seed(args.pr_number, args.commit)
    opponent = pick_opponent(roster, args.author, seed)
    if opponent is None:
        errors.append(
            "no registered opponent available: the base branch must list at least "
            f"one player besides {args.author}"
        )
        return emit(
            build_payload(
                author=args.author,
                commit=args.commit,
                base_sha=args.base_sha,
                opponent=None,
                score=0.0,
                games=[],
                errors=errors,
                warnings=warnings,
                status="rejected",
            ),
            1,
        )

    assert submitted is not None
    challenger = PlayerSource(args.author, submitted)
    rival = PlayerSource(opponent, (args.root / "players" / opponent / "main.py").read_text("utf-8"))

    with Sandbox(mode=args.sandbox, image=args.image) as sandbox:
        results = play_series(challenger, rival, sandbox, games=max(1, args.games))

    score, wins, losses = summarise(results)
    draws = len(results) - wins - losses
    print(f"{args.author} vs {opponent}: {score:.1f}/{len(results)} (W{wins} D{draws} L{losses})")

    # A game that never started is not a result.  Recording it with status "ok"
    # would move both ratings on the strength of a slow runner.
    infra = has_infrastructure_failure(results)
    if infra:
        errors.append(INFRA_MESSAGE)
        print(INFRA_MESSAGE, file=sys.stderr)

    return emit(
        build_payload(
            author=args.author,
            commit=args.commit,
            base_sha=args.base_sha,
            opponent=opponent,
            score=score,
            games=[result.to_dict() for result in results],
            errors=errors,
            warnings=warnings,
            status="infra" if infra else "ok",
        ),
        0,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arena.daily", description=__doc__)
    parser.add_argument("--author", required=True)
    parser.add_argument("--challenger", type=Path, required=True)
    parser.add_argument("--changed-files", type=Path, required=True)
    parser.add_argument("--commit", default="", help="head commit SHA")
    parser.add_argument("--base-sha", default="", help="base commit SHA")
    parser.add_argument("--pr-number", type=int, default=0, help="pull request number")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, default=Path("result.json"))
    parser.add_argument("--games", type=int, default=DEFAULT_GAMES)
    parser.add_argument("--sandbox", choices=("docker", "local"), default="docker")
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
