"""Scheduled tournaments: the playoff and the masters round robin.

Both read their roster from a snapshot the league server publishes to the data
branch (the API is only a fallback, because a CDN in front of the league used to
answer it with 403) and emit one JSON array of match results, which the publish
workflow forwards.  Every pair plays two games so colours alternate; both games
of the pair share one opening, so the position is faced from each side and only
skill moves the result.

A tournament runs on one variant at a time: the roster, the entry files and the
rating pool are all that variant's, so a 20x20 round robin never mixes in a
15x15 player who happens to be highly rated there.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from arena.protocol import INFRA_MESSAGE
from arena.referee import has_infrastructure_failure, play_series, summarise
from arena.sandbox import DEFAULT_IMAGE, PlayerSource, Sandbox
from arena.snapshot import read as read_snapshot, thinnest, top_rated
from arena.variants import VARIANTS, Variant

TIMEOUT_S = 20
SCHEMA_VERSION = 1


def fetch_roster(endpoint: str, kind: str, limit: int, variant: Variant) -> list[str]:
    path = "playoff" if kind == "playoff" else "rankings"
    url = f"{endpoint.rstrip('/')}/api/{path}?limit={limit}&variant={variant.key}"
    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as response:
        data = json.load(response)
    if "players" in data and isinstance(data["players"], list):
        entries = data["players"]
    else:
        entries = data
    names = []
    for entry in entries:
        names.append(entry["login"] if isinstance(entry, dict) else str(entry))
    return names


def roster_from(payload: dict, kind: str, limit: int, variant_key: str) -> list[str]:
    """Roster for one ladder, read from a published snapshot.

    Same two selections the server makes: the playoff fills in the players with
    the thinnest record, the masters takes the top of the ladder.
    """
    if kind == "playoff":
        return thinnest(payload, variant_key, limit)
    return top_rated(payload, variant_key, limit)


def load_player(root: Path, login: str, variant: Variant) -> PlayerSource:
    entry = root / "players" / login / variant.entry
    if not entry.is_file():
        raise SystemExit(
            f"players/{login}/{variant.entry} is missing from the repository"
        )
    return PlayerSource(login, entry.read_text("utf-8"))


def write_results(path: Path, results: list[dict]) -> None:
    """Write the results collected so far.

    Called after every pairing: a job that is killed by its own timeout still
    leaves a complete, parseable file covering the games that did finish.
    """
    path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", "utf-8")


def run_tournament(
    root: Path,
    roster: list[str],
    kind: str,
    games: int,
    sandbox: Sandbox,
    output: Path | None = None,
    variant: Variant | None = None,
    results: list[dict] | None = None,
) -> list[dict]:
    rules = variant if variant is not None else VARIANTS["main"]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # Callers that walk several variants pass the list in, so that a job killed
    # by its timeout still leaves everything played so far on disk.
    results = results if results is not None else []

    for first, second in itertools.combinations(roster, 2):
        a = load_player(root, first, rules)
        b = load_player(root, second, rules)
        played = play_series(a, b, sandbox, games=max(2, games), variant=rules)
        score, wins, losses = summarise(played)
        draws = len(played) - wins - losses
        print(
            f"{kind}/{rules.key}: {first} {score:.1f}/{len(played)} {second} "
            f"(W{wins} D{draws} L{losses})"
        )

        infra = has_infrastructure_failure(played)
        results.append(
            {
                "schema": SCHEMA_VERSION,
                "kind": kind,
                "variant": rules.key,
                # An unfinished game is not a result: the server refuses to
                # score it rather than moving two ratings on a slow runner.
                "status": "infra" if infra else "ok",
                "match_key": f"{kind}:{stamp}:{rules.key}:{first}:{second}",
                "challenger": first,
                "opponent": second,
                "commit": None,
                "base_sha": None,
                "pr_number": 0,
                "first_color": "black",
                "score": score,
                "games": [game.to_dict() for game in played],
                "errors": [INFRA_MESSAGE] if infra else [],
                "warnings": [],
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        if output is not None:
            write_results(output, results)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arena.league", description=__doc__)
    parser.add_argument("--kind", choices=("playoff", "masters"), required=True)
    parser.add_argument(
        "--ratings-file",
        type=Path,
        default=None,
        help="rating snapshot published by the league server (preferred source)",
    )
    parser.add_argument(
        "--endpoint", default="", help="league server base URL; fallback for the roster"
    )
    parser.add_argument(
        "--variant",
        choices=tuple(VARIANTS) + ("all",),
        default="main",
        help="board size and rule set to play, or 'all' for every ladder "
        "(default main: 15x15 free-style)",
    )
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--games", type=int, default=2)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, default=Path("results.json"))
    parser.add_argument("--sandbox", choices=("docker", "local"), default="docker")
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    args = parser.parse_args(argv)

    keys = tuple(VARIANTS) if args.variant == "all" else (args.variant,)
    results: list[dict] = []

    # Read once: a tournament plays for up to two hours, and a snapshot that
    # moves underneath it would change the roster halfway through the round
    # robin.  A broken file falls through to the API instead of aborting.
    snapshot = None
    if args.ratings_file is not None:
        try:
            snapshot = read_snapshot(args.ratings_file)
        except (OSError, ValueError) as exc:
            print(
                f"could not read the rating snapshot {args.ratings_file}: {exc}",
                file=sys.stderr,
            )
    if snapshot is None and not args.endpoint:
        raise SystemExit("no roster source: pass --ratings-file or --endpoint")

    with Sandbox(mode=args.sandbox, image=args.image) as sandbox:
        for key in keys:
            variant = VARIANTS[key]
            if snapshot is not None:
                roster = roster_from(snapshot, args.kind, args.limit, variant.key)
            else:
                roster = fetch_roster(args.endpoint, args.kind, args.limit, variant)
            if len(roster) < 2:
                print(
                    f"not enough registered players for {variant.key}, skipping",
                    file=sys.stderr,
                )
                continue
            run_tournament(
                args.root,
                roster,
                args.kind,
                args.games,
                sandbox,
                output=args.output,
                variant=variant,
                results=results,
            )
            print(f"{variant.key}: {len(roster)} players scheduled")

    write_results(args.output, results)
    print(f"{len(results)} matches played across {len(keys)} ladder(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
