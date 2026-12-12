"""Publish the rating table to a branch, so CI never reads it over HTTP.

The match workflow used to call ``GET /api/rankings`` from the runner.  That
request left GitHub's network and arrived through whatever CDN sits in front of
the league, which answered 403 often enough that the opponent draw silently
fell back to a uniform pick.  The snapshot reverses the direction: the server
pushes the table as an *outbound* call -- the same direction as the dispatch it
already performs -- and the workflow reads it from a commit of the data branch.
No credential, no CDN, no failure mode.

Only the numbers matter, and only approximately: the draw samples across the
rating axis, so a table written after the previous match is as good as a live
one.  ``games`` rides along because the playoff roster is chosen by the
thinnest record, not by rating.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from server.db import VARIANTS, Database
from server.github import GitHubClient

SNAPSHOT_PATH = "ratings.json"
# A branch of its own: writing to the default branch would trigger workflows and
# pollute every pull request's diff.
SNAPSHOT_BRANCH = "data"
# The same ceiling as GET /api/rankings, so a tournament cannot reach a player
# through the snapshot that the API would have hidden.
SNAPSHOT_LIMIT = 500
SNAPSHOT_SCHEMA = 1
SNAPSHOT_COMMIT_MESSAGE = "ratings snapshot"


def build(database: Database) -> dict:
    """The whole ladder set, in the shape ``arena.snapshot`` reads."""
    variants: dict[str, dict[str, dict]] = {}
    for variant in VARIANTS:
        variants[variant] = {
            player["login"]: {
                "rating": float(player["rating"]),
                "games": int(player["games"] or 0),
            }
            for player in database.leaderboard(SNAPSHOT_LIMIT, variant)
        }
    return {
        "schema": SNAPSHOT_SCHEMA,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "variants": variants,
    }


def publish(
    database: Database,
    client: GitHubClient,
    branch: str = SNAPSHOT_BRANCH,
    path: str = SNAPSHOT_PATH,
) -> dict:
    """Write the current table to ``branch``; returns what was published."""
    payload = build(database)
    client.put_file(
        path,
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        branch=branch,
        message=SNAPSHOT_COMMIT_MESSAGE,
    )
    return payload


def publish_safely(
    database: Database,
    client: GitHubClient,
    branch: str = SNAPSHOT_BRANCH,
    path: str = SNAPSHOT_PATH,
) -> None:
    """Publish without ever failing the call that triggered it.

    Runs as a background task *after* the result has been answered: a result the
    league has already scored must not be turned into a 500 by a snapshot that
    could not be pushed, and the next match will publish again anyway.

    Every failure is caught, not just :class:`GitHubError`: the database read and
    the JSON decode can raise too, and an exception escaping a background task
    is logged by the server after the response has already been sent.
    """
    try:
        publish(database, client, branch, path)
    except Exception as exc:  # noqa: BLE001 - a background task must never raise
        print(f"ratings snapshot was not published: {exc}", file=sys.stderr)
