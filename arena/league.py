"""Scheduled tournaments: the playoff and the masters round robin.

Both read their roster from the league server (the server holds the ratings, the
workflow holds no credentials) and emit one JSON array of match results, which
the publish workflow forwards.  Every pair plays two games so colours alternate.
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

TIMEOUT_S = 20
SCHEMA_VERSION = 1


def fetch_roster(endpoint: str, kind: str, limit: int) -> list[str]:
    path = "playoff" if kind == "playoff" else "rankings"
    url = f"{endpoint.rstrip('/')}/api/{path}?limit={limit}"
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


def load_player(root: Path, login: str) -> PlayerSource:
    entry = root / "players" / login / "main.py"
    if not entry.is_file():
        raise SystemExit(f"players/{login}/main.py is missing from the repository")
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
) -> list[dict]:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    results: list[dict] = []

    for first, second in itertools.combinations(roster, 2):
        a = load_player(root, first)
        b = load_player(root, second)
        played = play_series(a, b, sandbox, games=max(2, games))
        score, wins, losses = summarise(played)
        draws = len(played) - wins - losses
        print(f"{kind}: {first} {score:.1f}/{len(played)} {second} (W{wins} D{draws} L{losses})")

        infra = has_infrastructure_failure(played)
        results.append(
            {
                "schema": SCHEMA_VERSION,
                "kind": kind,
                # An unfinished game is not a result: the server refuses to
                # score it rather than moving two ratings on a slow runner.
                "status": "infra" if infra else "ok",
                "match_key": f"{kind}:{stamp}:{first}:{second}",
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
    parser.add_argument("--endpoint", required=True, help="league server base URL")
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--games", type=int, default=2)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, default=Path("results.json"))
    parser.add_argument("--sandbox", choices=("docker", "local"), default="docker")
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    args = parser.parse_args(argv)

    roster = fetch_roster(args.endpoint, args.kind, args.limit)
    if len(roster) < 2:
        print("not enough registered players, skipping", file=sys.stderr)
        args.output.write_text("[]\n", "utf-8")
        return 0

    with Sandbox(mode=args.sandbox, image=args.image) as sandbox:
        results = run_tournament(
            args.root, roster, args.kind, args.games, sandbox, output=args.output
        )

    write_results(args.output, results)
    print(f"{len(results)} matches scheduled for {len(roster)} players")
    return 0


if __name__ == "__main__":
    sys.exit(main())
