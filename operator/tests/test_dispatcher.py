import tempfile
import unittest
from pathlib import Path

from server.db import DAILY_DISPATCH_LIMIT, MAX_DISPATCHES_PER_HEAD, Database
from server.dispatcher import Dispatcher
from server.github import GitHubError


class FakeClient:
    """Stands in for GitHubClient so tests never touch the network."""

    def __init__(self, fail: bool = False, files=None):
        self.fail = fail
        # ``files=None`` keeps the default submission; the string "boom" makes
        # the listing itself fail.
        self.files = ["players/alice/main.py"] if files is None else files
        self.calls: list[int] = []

    def dispatch(self, pr_number: int) -> None:
        if self.fail:
            raise GitHubError("boom")
        self.calls.append(pr_number)

    def pull_request_files(self, pr_number: int) -> list[str]:
        if self.files == "boom":
            raise GitHubError("boom")
        return self.files


def payload(action="opened", number=7, draft=False, base="main", author="alice", head="sha1"):
    return {
        "action": action,
        "pull_request": {
            "number": number,
            "draft": draft,
            "user": {"login": author},
            "head": {"sha": head},
            "base": {"ref": base},
        },
    }


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "d.db")

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, fail=False, files=None):
        client = FakeClient(fail=fail, files=files)
        return Dispatcher(client, self.db, "main"), client

    def test_opened_dispatches(self):
        dispatcher, client = self.make()
        outcome = dispatcher.handle(payload(), "d-1", "opened")
        self.assertEqual(outcome.status, "dispatched")
        self.assertEqual(client.calls, [7])

    def test_draft_is_skipped(self):
        dispatcher, client = self.make()
        outcome = dispatcher.handle(payload(draft=True), "d-1", "opened")
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(client.calls, [])

    def test_ready_for_review_dispatches_a_draft(self):
        dispatcher, client = self.make()
        outcome = dispatcher.handle(payload(action="ready_for_review"), "d-2", "ready_for_review")
        self.assertEqual(outcome.status, "dispatched")

    def test_other_base_branch_is_skipped(self):
        dispatcher, client = self.make()
        outcome = dispatcher.handle(payload(base="dev"), "d-3", "opened")
        self.assertEqual(outcome.reason, "targets 'dev', not 'main'")

    def test_closed_action_is_skipped(self):
        dispatcher, client = self.make()
        outcome = dispatcher.handle(payload(action="closed"), "d-4", "closed")
        self.assertIn("not playable", outcome.reason)

    def test_same_delivery_is_not_handled_twice(self):
        dispatcher, client = self.make()
        dispatcher.handle(payload(), "same", "opened")
        outcome = dispatcher.handle(payload(), "same", "opened")
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(client.calls, [7])

    def test_a_push_after_a_scored_board_is_still_played(self):
        # A pull request can score on one board and be rejected on another.  The
        # fix has to be playable, so a push is never skipped just because some
        # board already settled; the server answers the replay with duplicate_pr.
        self.db.record(
            {
                "match_key": "k1",
                "kind": "daily",
                "pr_number": 7,
                "challenger": "alice",
                "opponent": "bob",
                "score": 1.0,
                "status": "ok",
                "games": [
                    {"black": "alice", "white": "bob", "winner": "black", "reason": "five"}
                ],
            }
        )
        dispatcher, client = self.make()
        outcome = dispatcher.handle(
            payload(action="synchronize", head="sha2"), "d-5", "synchronize"
        )
        self.assertEqual(outcome.status, "dispatched")
        self.assertEqual(client.calls, [7])

    def test_a_commit_is_dispatched_at_most_twice(self):
        # Reopening the same pull request used to start a match job every time.
        dispatcher, client = self.make()
        first = dispatcher.handle(payload(), "d-1", "opened")
        replay = dispatcher.handle(payload(action="reopened"), "d-2", "reopened")
        third = dispatcher.handle(payload(action="reopened"), "d-3", "reopened")
        self.assertEqual(first.status, "dispatched")
        self.assertEqual(replay.status, "dispatched")
        self.assertEqual(third.status, "skipped")
        self.assertEqual(client.calls, [7] * MAX_DISPATCHES_PER_HEAD)

    def test_a_new_commit_gets_a_fresh_budget(self):
        dispatcher, client = self.make()
        for attempt, head in enumerate(("sha1", "sha1", "sha2")):
            outcome = dispatcher.handle(
                payload(head=head), f"d-{attempt}", "synchronize"
            )
            self.assertEqual(outcome.status, "dispatched")
        self.assertEqual(len(client.calls), 3)

    def test_daily_dispatch_quota_bounds_ci_minutes(self):
        dispatcher, client = self.make()
        for index in range(DAILY_DISPATCH_LIMIT):
            outcome = dispatcher.handle(
                payload(number=100 + index, head=f"sha{index}"),
                f"q-{index}",
                "opened",
            )
            self.assertEqual(outcome.status, "dispatched")
        outcome = dispatcher.handle(payload(number=999, head="sha999"), "q-end", "opened")
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("quota", outcome.reason)
        self.assertEqual(len(client.calls), DAILY_DISPATCH_LIMIT)

    def test_a_bot_pull_request_is_skipped(self):
        # Dependabot opens one pull request per dependency; none of them is a
        # submission, and playing them burned a match job each.
        dispatcher, client = self.make()
        outcome = dispatcher.handle(
            payload(author="dependabot[bot]", head="sha-dep"), "d-7", "opened"
        )
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("bot", outcome.reason)
        self.assertEqual(client.calls, [])

    def test_a_pull_request_that_touches_no_player_file_is_skipped(self):
        dispatcher, client = self.make(files=["README.md", "arena/board.py"])
        outcome = dispatcher.handle(payload(), "d-8", "opened")
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("does not touch players/alice/", outcome.reason)
        self.assertEqual(client.calls, [])

    def test_a_pull_request_that_touches_the_player_directory_is_played(self):
        dispatcher, client = self.make(files=["players/alice/renju.py", "README.md"])
        outcome = dispatcher.handle(payload(), "d-9", "opened")
        self.assertEqual(outcome.status, "dispatched")
        self.assertEqual(client.calls, [7])

    def test_a_failed_file_listing_does_not_drop_a_submission(self):
        # Fail open: the match job re-validates the diff anyway, so an API blip
        # must not silently discard a real request.
        dispatcher, client = self.make(files="boom")
        outcome = dispatcher.handle(payload(), "d-10", "opened")
        self.assertEqual(outcome.status, "dispatched")
        self.assertEqual(client.calls, [7])

    def test_the_author_check_ignores_case(self):
        dispatcher, client = self.make(files=["players/Alice/main.py"])
        outcome = dispatcher.handle(payload(), "d-11", "opened")
        self.assertEqual(outcome.status, "dispatched")

    def test_dispatch_failure_is_recorded(self):
        dispatcher, client = self.make(fail=True)
        outcome = dispatcher.handle(payload(), "d-6", "opened")
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(self.db.recent_dispatches(1)[0]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
