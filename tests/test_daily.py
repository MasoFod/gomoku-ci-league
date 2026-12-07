import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from arena.daily import load_roster, main, pick_opponent

# Deliberately inline: the test suite must not depend on which players happen to
# be registered in the repository.
SAMPLE_BOT = (
    "import sys\n"
    "sys.stdin.readline()\n"
    "for _ in sys.stdin:\n"
    "    sys.stdout.write('7 7' + chr(10))\n"
    "    sys.stdout.flush()\n"
)


class DailyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "players" / "example-bot").mkdir(parents=True)
        (self.root / "players" / "example-bot" / "main.py").write_text(SAMPLE_BOT, "utf-8")
        (self.root / "players" / "alice").mkdir(parents=True)
        (self.root / "players" / "alice" / "main.py").write_text(SAMPLE_BOT, "utf-8")
        self.changed = self.root / "changed.txt"
        self.changed.write_text("players/alice/main.py\n", "utf-8")
        self.output = self.root / "result.json"

    def tearDown(self):
        self._tmp.cleanup()

    def invoke(self, sandbox="local", challenger=None):
        return main(
            [
                "--author", "alice",
                "--challenger", str(challenger or self.root / "players" / "alice" / "main.py"),
                "--changed-files", str(self.changed),
                "--commit", "abc123",
                "--root", str(self.root),
                "--output", str(self.output),
                "--sandbox", sandbox,
            ]
        )

    def payload(self):
        return json.loads(self.output.read_text("utf-8"))

    def test_roster_and_deterministic_pick(self):
        roster = load_roster(self.root)
        self.assertEqual(roster, ["alice", "example-bot"])
        first = pick_opponent(roster, "alice", "abc123")
        self.assertEqual(first, "example-bot")
        self.assertEqual(first, pick_opponent(roster, "alice", "abc123"))

    def test_daily_match_produces_ok_result(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 0)
        payload = self.payload()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["challenger"], "alice")
        self.assertEqual(payload["opponent"], "example-bot")
        self.assertEqual(len(payload["games"]), 2)
        self.assertIn(payload["score"], (0.0, 0.5, 1.0, 1.5, 2.0))

    def test_one_pr_keeps_the_same_opponent_across_commits(self):
        from arena.daily import match_seed

        roster = ["alice", "bob", "carol", "dave"]
        drawn = {pick_opponent(roster, "alice", match_seed(42, f"c{i}")) for i in range(10)}
        self.assertEqual(len(drawn), 1, "one PR must face exactly one opponent")

        # Commit-keyed seeds are what allowed the exploit: they drift on every push.
        drifted = {pick_opponent(roster, "alice", f"commit:{i}") for i in range(20)}
        self.assertGreater(len(drifted), 1)

    def test_new_player_absent_from_base_is_accepted(self):
        import shutil

        shutil.rmtree(self.root / "players" / "alice")
        incoming = self.root / "incoming" / "main.py"
        incoming.parent.mkdir()
        incoming.write_text(SAMPLE_BOT, "utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke(challenger=incoming)
        self.assertEqual(code, 0)
        self.assertEqual(self.payload()["status"], "ok")

    def test_missing_submitted_file_is_rejected(self):
        (self.root / "players" / "alice" / "main.py").unlink()
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 1)
        self.assertTrue(any("could not be read" in e for e in self.payload()["errors"]))

    def test_rejected_pr_skips_the_match(self):
        self.changed.write_text("players/alice/helper.py\n", "utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 1)
        payload = self.payload()
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["games"], [])
        self.assertTrue(payload["errors"])


if __name__ == "__main__":
    unittest.main()
