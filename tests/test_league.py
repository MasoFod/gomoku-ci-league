import tempfile
import unittest
from pathlib import Path

from arena import variants
from arena.daily import load_roster
from arena.league import run_tournament
from arena.sandbox import Sandbox

SAMPLE_BOT = (
    "import sys\n"
    "sys.stdin.readline()  # start\n"
    "sys.stdin.readline()  # opening\n"
    "for _ in sys.stdin:\n"
    "    sys.stdout.write('0 0' + chr(10))\n"
    "    sys.stdout.flush()\n"
)


class LeagueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for name in ("alice", "bob", "carol"):
            target = self.root / "players" / name
            target.mkdir(parents=True)
            (target / "main.py").write_text(SAMPLE_BOT, "utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_round_robin_pairs_every_player_once(self):
        with Sandbox(mode="local") as sandbox:
            results = run_tournament(
                self.root, ["alice", "bob", "carol"], "masters", 2, sandbox
            )
        self.assertEqual(len(results), 3)
        pairs = {(r["challenger"], r["opponent"]) for r in results}
        self.assertEqual(pairs, {("alice", "bob"), ("alice", "carol"), ("bob", "carol")})
        for result in results:
            self.assertEqual(result["kind"], "masters")
            self.assertEqual(len(result["games"]), 2)
            self.assertTrue(result["match_key"].startswith("masters:"))
            self.assertLessEqual(result["score"], 2.0)

    def test_roster_ignores_directories_without_program(self):
        (self.root / "players" / "dave").mkdir()
        roster = load_roster(self.root, variants.get("main"))
        self.assertEqual(roster, ["alice", "bob", "carol"])

    def test_a_round_robin_plays_one_ladder_at_a_time(self):
        # Only alice and bob ship a 20x20 program, so the variant's roster is
        # those two and the results say which board they played on.
        renju = variants.get("renju")
        for name in ("alice", "bob"):
            (self.root / "players" / name / renju.entry).write_text(SAMPLE_BOT, "utf-8")
        with Sandbox(mode="local") as sandbox:
            results = run_tournament(
                self.root, ["alice", "bob"], "masters", 2, sandbox, variant=renju
            )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["variant"], "renju")
        self.assertIn("renju", results[0]["match_key"])
        self.assertTrue(all(game["variant"] == "renju" for game in results[0]["games"]))


if __name__ == "__main__":
    unittest.main()
