"""Daily match: validate a pull request, pick opponents, play every entry.

This entry point runs inside the pull-request job, which has no secrets.  It
never checks out the pull request head into the working tree; the challenger's
programs are read from a directory handed in by the workflow, and the trusted
referee plus the opponent pool always come from the base revision.

A pull request may touch any subset of the four entry files, so it may produce
one match per variant.  Each match is scored in its own rating pool.

    python -m arena.daily --author alice \
        --challenger-dir /tmp/challenger --changed-files changed.txt \
        --commit "$GITHUB_SHA" --ratings-file /tmp/ratings.json \
        --output result.json

``--ratings-file`` is the snapshot the workflow fetched from the server's data
branch; ``--endpoint`` is the older HTTP fallback and no longer the main source.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from arena.protocol import INFRA_MESSAGE
from arena.referee import has_infrastructure_failure, play_series, summarise
from arena.sandbox import DEFAULT_IMAGE, PlayerSource, Sandbox
from arena.snapshot import ratings as snapshot_ratings, read as read_snapshot
from arena.validate import entry_path, entry_variants, validate
from arena.variants import DEFAULT_VARIANT, VARIANTS, Variant

SCHEMA_VERSION = 1
# A submission is a whole series, not a single game: ten games keep a lucky
# opening or one bad time-out from deciding a rating.  Ten games between two
# deterministic programs would otherwise be one board repeated five times each
# way, so the referee supplies the openings (see arena.referee.play_series).
DEFAULT_GAMES = 10
RATINGS_TIMEOUT_S = 20
# Mirrors server.elo.DEFAULT_RATING.  The two trees are deployed separately, so
# the constant is repeated rather than imported across the boundary.
DEFAULT_RATING = 1500.0


def load_roster(root: Path, variant: Variant) -> list[str]:
    """Every directory shipping this variant's entry file is a player of it."""
    base = root / "players"
    if not base.is_dir():
        return []
    return sorted(
        child.name
        for child in base.iterdir()
        if child.is_dir() and (child / variant.entry).is_file()
    )


def match_seed(pr_number: int, commit: str) -> str:
    """Seed for the opponent draw.

    Keyed on the pull request, not the commit: with a commit-keyed seed a player
    could push repeatedly and get a fresh opponent each time, effectively
    choosing who to play.  One PR therefore faces exactly one opponent per
    variant.
    """
    return f"pr:{pr_number}" if pr_number else f"commit:{commit}"


def fetch_ratings(
    endpoint: str, variant: Variant, timeout_s: float = RATINGS_TIMEOUT_S
) -> dict[str, float]:
    """Current Elo table for one variant, keyed by lower-cased login.

    An empty mapping means "no usable ratings": the match still has to happen,
    and a missing table only costs the draw its shape.
    """
    url = f"{endpoint.rstrip('/')}/api/rankings?limit=500&variant={variant.key}"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            data = json.load(response)
    except (OSError, ValueError) as exc:
        print(f"could not read ratings from {url}: {exc}", file=sys.stderr)
        return {}

    players = data.get("players") if isinstance(data, dict) else None
    if not isinstance(players, list):
        print(f"unexpected ratings payload from {url}", file=sys.stderr)
        return {}

    ratings: dict[str, float] = {}
    for entry in players:
        if not isinstance(entry, dict):
            continue
        login = entry.get("login")
        rating = entry.get("rating")
        if isinstance(login, str) and isinstance(rating, (int, float)):
            ratings[login.lower()] = float(rating)
    return ratings


def load_ratings(
    ratings_file: Path | None, endpoint: str, variant: Variant
) -> dict[str, float]:
    """The Elo table for the draw: the published snapshot first, the API second.

    The snapshot is a file the workflow fetched from the server's data branch, so
    nothing in front of the league can refuse it.  The HTTP call stays only as a
    fallback for a checkout that has no snapshot yet: it is the call that used to
    come back 403 whenever a CDN stopped liking GitHub's runners.
    """
    if ratings_file is not None:
        try:
            return snapshot_ratings(read_snapshot(ratings_file), variant.key)
        except (OSError, ValueError) as exc:
            print(
                f"could not read the rating snapshot {ratings_file}: {exc}",
                file=sys.stderr,
            )
    if endpoint:
        return fetch_ratings(endpoint, variant)
    return {}


def pick_opponent(
    roster: list[str],
    author: str,
    seed: str,
    ratings: dict[str, float] | None = None,
) -> str | None:
    """Deterministically draw an opponent other than the challenger.

    The draw is seeded so an audit can replay it, and it is uniform over the
    *rating axis* rather than over the list of players: one target score is
    sampled between the lowest and the highest rating, and the player closest to
    it plays.  A crowded middle of the table therefore does not monopolise the
    draw, and every point of the ladder is equally likely to be faced.

    ``ratings`` maps lower-cased logins to current Elo.  A registered player the
    league has never rated counts as DEFAULT_RATING, which is the value the
    server would give them.  Without a rating table the draw falls back to
    picking a player uniformly, which is all a brand-new league can do.
    """
    pool = [name for name in roster if name.lower() != author.lower()]
    if not pool:
        return None

    rng = random.Random(seed)
    if ratings:
        table = sorted((ratings.get(name.lower(), DEFAULT_RATING), name) for name in pool)
        low, high = table[0][0], table[-1][0]
        if high > low:
            target = rng.uniform(low, high)
            return min(table, key=lambda row: (abs(row[0] - target), row[1]))[1]
        # Every candidate sits on the same score.  Nearest-match would always
        # return the same name, which is not a draw at all.
    return rng.choice(pool)


def build_payload(
    *,
    author: str,
    commit: str,
    base_sha: str,
    opponent: str | None,
    pr_number: int,
    score: float,
    games: list,
    errors: list[str],
    warnings: list[str],
    status: str,
    variant: Variant,
) -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "kind": "daily",
        "variant": variant.key,
        "status": status,
        "match_key": f"{commit}:{author}:{opponent or 'none'}:{variant.key}",
        "challenger": author,
        "opponent": opponent,
        # The workflow keys its PR comment and auto-merge on this field, and the
        # server uses it for PR-level dedup and the daily cap.  Zero means the
        # run did not come from a pull request, so it is sent as null.
        "pr_number": pr_number or None,
        "commit": commit,
        "base_sha": base_sha,
        "first_color": "black",
        "score": score,
        "games": games,
        "errors": errors,
        "warnings": warnings,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def read_submitted(directory: Path) -> dict[str, str]:
    """Entry files the pull request shipped, keyed by variant."""
    submitted: dict[str, str] = {}
    for variant in VARIANTS.values():
        path = directory / variant.entry
        if path.is_file():
            submitted[variant.key] = path.read_text("utf-8")
    return submitted


def run(args: argparse.Namespace) -> int:
    relatives = [
        line.strip()
        for line in args.changed_files.read_text("utf-8").splitlines()
        if line.strip()
    ]
    submitted = read_submitted(args.challenger_dir)
    overrides = {
        entry_path(args.author, variant): submitted[variant.key]
        for variant in VARIANTS.values()
        if variant.key in submitted
    }
    warnings, errors = validate(args.root, args.author, relatives, overrides=overrides)

    targets = entry_variants(relatives, args.author)
    for variant in targets:
        if variant.key not in submitted:
            errors.append(f"{entry_path(args.author, variant)}: the submitted program could not be read")

    payloads: list[dict] = []

    def emit() -> int:
        args.output.write_text(
            json.dumps(payloads, indent=2, ensure_ascii=False) + "\n", "utf-8"
        )
        for payload in payloads:
            print(
                json.dumps(
                    {
                        "variant": payload["variant"],
                        "status": payload["status"],
                        "score": payload["score"],
                        "errors": payload["errors"],
                    },
                    ensure_ascii=False,
                )
            )
        return 0 if all(payload["status"] != "rejected" for payload in payloads) else 1

    if errors:
        payloads.append(
            build_payload(
                author=args.author,
                commit=args.commit,
                base_sha=args.base_sha,
                opponent=None,
                pr_number=args.pr_number,
                score=0.0,
                games=[],
                errors=errors,
                warnings=warnings,
                status="rejected",
                variant=targets[0] if targets else VARIANTS[DEFAULT_VARIANT],
            )
        )
        return emit()

    seed = match_seed(args.pr_number, args.commit)
    with Sandbox(mode=args.sandbox, image=args.image) as sandbox:
        for variant in targets:
            payloads.append(
                play_variant(args, variant, submitted, sandbox, seed, warnings)
            )

    return emit()


def play_variant(
    args: argparse.Namespace,
    variant: Variant,
    submitted: dict[str, str],
    sandbox: Sandbox,
    seed: str,
    inherited_warnings: list[str],
) -> dict:
    """Play one variant of this pull request and return its match payload."""
    warnings = list(inherited_warnings)
    roster = load_roster(args.root, variant)
    ratings = load_ratings(args.ratings_file, args.endpoint, variant)
    if not ratings and (args.ratings_file or args.endpoint):
        warnings.append(
            "no ratings were available, so the opponent was drawn uniformly "
            "from the roster instead of across the rating table"
        )
    opponent = pick_opponent(roster, args.author, seed, ratings)
    if opponent is None:
        # A brand-new variant has nobody to play yet.  Refusing the pull request
        # would mean the first player can never open the ladder, so the entry is
        # accepted and simply carries no result: the server refuses to score a
        # match with no games.
        warnings.append(
            f"no registered opponent yet in {variant.label}: the entry is merged "
            "and takes part from the next match on"
        )
        print(f"{variant.key}: no opponent available, nothing to play", file=sys.stderr)
        return build_payload(
            author=args.author,
            commit=args.commit,
            base_sha=args.base_sha,
            opponent=None,
            pr_number=args.pr_number,
            score=0.0,
            games=[],
            errors=[],
            warnings=warnings,
            status="ok",
            variant=variant,
        )

    challenger = PlayerSource(args.author, submitted[variant.key])
    rival = PlayerSource(
        opponent, (args.root / "players" / opponent / variant.entry).read_text("utf-8")
    )
    results = play_series(
        challenger, rival, sandbox, games=max(1, args.games), variant=variant
    )

    score, wins, losses = summarise(results)
    draws = len(results) - wins - losses
    print(
        f"{variant.key}: {args.author} vs {opponent}: "
        f"{score:.1f}/{len(results)} (W{wins} D{draws} L{losses})"
    )

    # A game that never started is not a result.  Recording it with status "ok"
    # would move both ratings on the strength of a slow runner.
    infra = has_infrastructure_failure(results)
    errors: list[str] = []
    if infra:
        errors.append(INFRA_MESSAGE)
        print(INFRA_MESSAGE, file=sys.stderr)

    return build_payload(
        author=args.author,
        commit=args.commit,
        base_sha=args.base_sha,
        opponent=opponent,
        pr_number=args.pr_number,
        score=score,
        games=[result.to_dict() for result in results],
        errors=errors,
        warnings=warnings,
        status="infra" if infra else "ok",
        variant=variant,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arena.daily", description=__doc__)
    parser.add_argument("--author", required=True)
    parser.add_argument(
        "--challenger-dir",
        type=Path,
        required=True,
        help="directory holding the entry files extracted from the pull request",
    )
    parser.add_argument("--changed-files", type=Path, required=True)
    parser.add_argument("--commit", default="", help="head commit SHA")
    parser.add_argument("--base-sha", default="", help="base commit SHA")
    parser.add_argument("--pr-number", type=int, default=0, help="pull request number")
    parser.add_argument(
        "--ratings-file",
        type=Path,
        default=None,
        help="rating snapshot published by the league server (preferred source)",
    )
    parser.add_argument(
        "--endpoint",
        default="",
        help="league server base URL; fallback for the ratings the draw samples across",
    )
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, default=Path("result.json"))
    parser.add_argument("--games", type=int, default=DEFAULT_GAMES)
    parser.add_argument("--sandbox", choices=("docker", "local"), default="docker")
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
