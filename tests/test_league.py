import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from arena import variants
from arena.daily import load_roster
from arena.league import fetch_roster, run_stamp, run_tournament, write_results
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

    def test_a_response_that_is_not_a_roster_is_refused(self):
        # Iterating a dict here used to turn its keys into player names, and the
        # failure surfaced much later as "players/error/main.py is missing".
        with mock.patch("arena.league.get_json", return_value={"error": "nope"}):
            with self.assertRaises(ValueError):
                fetch_roster("http://example.invalid", "masters", 8, variants.get("main"))

    def test_a_roster_entry_without_a_file_is_skipped(self):
        # The snapshot can name a player whose entry file was deleted since it
        # was published; the rest of the round robin must still run.
        (self.root / "players" / "bob" / "main.py").unlink()
        with Sandbox(mode="local") as sandbox:
            results = run_tournament(
                self.root, ["alice", "bob", "carol"], "masters", 2, sandbox
            )
        pairs = {(result["challenger"], result["opponent"]) for result in results}
        self.assertEqual(pairs, {("alice", "carol")})

    def test_write_results_replaces_the_file_atomically(self):
        target = self.root / "results.json"
        write_results(target, [{"match_key": "a"}])
        self.assertEqual(json.loads(target.read_text("utf-8")), [{"match_key": "a"}])
        leftovers = [path.name for path in self.root.iterdir() if path.suffix == ".tmp"]
        self.assertEqual(leftovers, [])

    def test_the_run_stamp_separates_two_attempts(self):
        # A date-only stamp made a same-day rerun collide with the first attempt
        # and every pairing was dropped as a duplicate.
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "1001"}):
            self.assertEqual(run_stamp(), "1001")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "1002"}):
            self.assertEqual(run_stamp(), "1002")
        with mock.patch.dict(os.environ):
            os.environ.pop("GITHUB_RUN_ID", None)
            self.assertRegex(run_stamp(), r"^\d{8}T\d{6}Z$")

    def test_two_runs_of_the_same_pairing_get_different_keys(self):
        with Sandbox(mode="local") as sandbox:
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "2001"}):
                first = run_tournament(self.root, ["alice", "bob"], "masters", 2, sandbox)
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "2002"}):
                second = run_tournament(self.root, ["alice", "bob"], "masters", 2, sandbox)
        self.assertNotEqual(first[0]["match_key"], second[0]["match_key"])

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
