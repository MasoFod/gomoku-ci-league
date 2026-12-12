"""Decide whether a pull request event should start a match.

The pull request itself never runs anything.  The server is the only caller of
``arena.yml``, and this module is the policy that call obeys.

Rules:

* only pull requests targeting the default branch
* drafts wait until they are marked ready for review
* only pull requests that touch ``players/<author>/`` are played, and bots are
  never played: a dependency bump is not a submission
* a pull request whose files cannot be listed is played anyway, so an API blip
  cannot silently drop a real submission
* ``opened`` / ``reopened`` / ``ready_for_review`` start a match
* ``synchronize`` starts a match too: the opponent is seeded by the pull request
  number, so a push cannot reroll the draw, and a submission that scored on one
  board while being rejected on another has to stay fixable.  A board that
  already settled is answered by the server with ``duplicate_pr``
* a GitHub delivery id is honoured once, which makes redelivery harmless
* one commit is sent to the workflow at most ``MAX_DISPATCHES_PER_HEAD`` times,
  so closing and reopening a pull request cannot start match jobs forever
* one author gets at most ``DAILY_DISPATCH_LIMIT`` match jobs a day, which bounds
  the CI minutes a single account can spend across many pull requests

The last two are the compute-side quotas.  Capping *scored* results says nothing
about a pull request that is reopened in a loop and never scores at all.
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass

from server.db import (
    DAILY_DISPATCH_LIMIT,
    MAX_DISPATCHES_PER_HEAD,
    Database,
)
from server.github import GitHubClient, GitHubError

PLAYABLE_ACTIONS = frozenset({"opened", "reopened", "ready_for_review", "synchronize"})


@dataclass(frozen=True)
class Outcome:
    status: str  # dispatched | skipped | failed
    reason: str
    pr_number: int | None = None
    head: str | None = None

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "reason": self.reason,
            "pr_number": self.pr_number,
            "head": self.head,
        }


class Dispatcher:
    def __init__(
        self,
        client: GitHubClient,
        db: Database,
        default_branch: str = "main",
    ) -> None:
        self.client = client
        self.db = db
        self.default_branch = default_branch
        # The quota checks below read counters and then start a job.  Two
        # deliveries handled at once (a webhook and a manual dispatch, or a
        # redelivery racing the first attempt) would both see room and both
        # spend it, so the whole decision is serialised.  Dispatches are rare
        # enough that holding the lock across the API call costs nothing.
        self._lock = threading.Lock()

    def handle(self, payload: dict, delivery_id: str, action: str) -> Outcome:
        with self._lock:
            return self._handle(payload, delivery_id, action)

    def _handle(self, payload: dict, delivery_id: str, action: str) -> Outcome:
        pr = payload.get("pull_request") or {}
        number = pr.get("number") or payload.get("number")
        head = (pr.get("head") or {}).get("sha")
        author = (pr.get("user") or {}).get("login")
        base = (pr.get("base") or {}).get("ref")
        draft = bool(pr.get("draft"))

        def skip(reason: str) -> Outcome:
            if number:
                self.db.record_dispatch(
                    delivery_id, number, head, action, "skipped", reason, author
                )
            return Outcome("skipped", reason, number, head)

        if action not in PLAYABLE_ACTIONS:
            return skip(f"action {action!r} is not playable")
        if base != self.default_branch:
            return skip(f"targets {base!r}, not {self.default_branch!r}")
        if draft and action != "ready_for_review":
            return skip("draft pull request")
        if not number or not author or not head:
            return skip("incomplete payload")
        if self.db.delivery_seen(delivery_id):
            return skip("delivery already handled")

        # A dependency bump or a documentation change is not a submission, and a
        # match job for one costs ten games of CI and posts a rejection comment
        # on a pull request that never asked to play.  GitHub reserves the
        # ``[bot]`` suffix, so the author check cannot be spoofed.
        if author.endswith("[bot]"):
            return skip("bot pull requests are not played")
        if not self._touches_player(author, number):
            return skip(f"this pull request does not touch players/{author}/")

        # A push is always played, even on a pull request that already scored on
        # another board.  Skipping it used to look like a saving, but the draw is
        # seeded by the pull request number, so a push cannot change the opponent
        # anyway -- while a submission whose 15x15 entry scored and whose renju
        # entry was rejected could never be replayed.  Replaying an already
        # scored board is answered by the server with "duplicate_pr" and moves no
        # rating, and the quotas below bound what a push can cost.

        # Compute quotas.  A commit may be played twice (a replay is legitimate
        # when the sandbox never came up) but never a third time, and no author
        # may start more than a handful of jobs a day.
        if self.db.dispatch_count(number, head) >= MAX_DISPATCHES_PER_HEAD:
            return skip("this commit was already dispatched")
        if self.db.dispatches_today(author) >= DAILY_DISPATCH_LIMIT:
            return skip("daily dispatch quota for this author is exhausted")

        try:
            self.client.dispatch(number)
        except GitHubError as exc:
            self.db.record_dispatch(
                delivery_id, number, head, action, "failed", str(exc), author
            )
            return Outcome("failed", str(exc), number, head)

        self.db.record_dispatch(
            delivery_id, number, head, action, "dispatched", "ok", author
        )
        return Outcome("dispatched", "ok", number, head)

    def _touches_player(self, author: str, number: int) -> bool:
        """True when the pull request changes something under ``players/<author>/``.

        One API call, and it fails open: a broken listing must not stop a real
        submission.  The match job re-validates the diff anyway, so the cost of
        being wrong here is a wasted run, not a bad result.
        """
        try:
            paths = self.client.pull_request_files(number)
        except GitHubError as exc:
            print(f"could not list the files of #{number}: {exc}", file=sys.stderr)
            return True
        prefix = f"players/{author.lower()}/"
        return any(path.lower().startswith(prefix) for path in paths)

    def handle_safe(self, payload: dict, delivery_id: str, action: str) -> Outcome:
        """Same as :meth:`handle` but never lets an exception escape a background task."""
        try:
            return self.handle(payload, delivery_id, action)
        except Exception as exc:  # noqa: BLE001 - last line of defence
            number = (payload.get("pull_request") or {}).get("number")
            if number:
                self.db.record_dispatch(
                    delivery_id, number, None, action, "failed", f"unexpected: {exc}"
                )
            return Outcome("failed", f"unexpected: {exc}", number, None)
