import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from arena import variants
from arena.daily import (
    DEFAULT_GAMES,
    MAX_GAMES,
    fetch_ratings,
    game_count,
    load_roster,
    main,
    pick_opponent,
)

# Deliberately inline: the test suite must not depend on which players happen to
# be registered in the repository.  It plays the corner, which no opening in the
# book touches, so the fixture never loses to a stone it was not told about.
SAMPLE_BOT = (
    "import sys\n"
    "sys.stdin.readline()  # start\n"
    "sys.stdin.readline()  # opening\n"
    "for _ in sys.stdin:\n"
    "    sys.stdout.write('0 0' + chr(10))\n"
    "    sys.stdout.flush()\n"
)

MAIN = variants.get("main")
BIG = variants.get("big")


class DailyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.incoming = self.root / "incoming"
        for login in ("alice", "example-bot"):
            self.write(f"players/{login}/main.py", SAMPLE_BOT)
        self.write("incoming/main.py", SAMPLE_BOT)
        self.changed = self.root / "changed.txt"
        self.changed.write_text("players/alice/main.py\n", "utf-8")
        self.output = self.root / "result.json"

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, relative: str, body: str) -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, "utf-8")

    def invoke(self, challenger_dir=None, sandbox="local", pr_number=None):
        argv = [
            "--author", "alice",
            "--challenger-dir", str(challenger_dir or self.incoming),
            "--changed-files", str(self.changed),
            "--commit", "abc123",
            "--root", str(self.root),
            "--output", str(self.output),
            "--sandbox", sandbox,
        ]
        if pr_number is not None:
            argv += ["--pr-number", str(pr_number)]
        return main(argv)

    def payloads(self):
        return json.loads(self.output.read_text("utf-8"))

    def test_roster_and_deterministic_pick(self):
        roster = load_roster(self.root, MAIN)
        self.assertEqual(roster, ["alice", "example-bot"])
        first = pick_opponent(roster, "alice", "abc123")
        self.assertEqual(first, "example-bot")
        self.assertEqual(first, pick_opponent(roster, "alice", "abc123"))

    def test_the_roster_is_per_variant(self):
        self.write("players/carol/big.py", SAMPLE_BOT)
        self.assertEqual(load_roster(self.root, BIG), ["carol"])
        self.assertEqual(load_roster(self.root, MAIN), ["alice", "example-bot"])

    def test_daily_match_produces_ok_result(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 0)
        payload = self.payloads()[0]
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["variant"], "main")
        self.assertEqual(payload["challenger"], "alice")
        self.assertEqual(payload["opponent"], "example-bot")
        self.assertEqual(len(payload["games"]), DEFAULT_GAMES)
        self.assertEqual(DEFAULT_GAMES, 10)
        self.assertGreaterEqual(payload["score"], 0.0)
        self.assertLessEqual(payload["score"], float(DEFAULT_GAMES))
        self.assertEqual(payload["score"] * 2, int(payload["score"] * 2))
        self.assertIsNone(payload["pr_number"], "a local run has no pull request")

    def test_payload_carries_the_pr_number(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke(pr_number=42)
        self.assertEqual(code, 0)
        self.assertEqual(self.payloads()[0]["pr_number"], 42)

    def test_each_touched_entry_gets_its_own_match(self):
        for login in ("alice", "example-bot"):
            self.write(f"players/{login}/big.py", SAMPLE_BOT)
        self.write("incoming/big.py", SAMPLE_BOT)
        self.changed.write_text("players/alice/main.py\nplayers/alice/big.py\n", "utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 0)
        payloads = self.payloads()
        self.assertEqual({payload["variant"] for payload in payloads}, {"main", "big"})
        for payload in payloads:
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(len(payload["games"]), DEFAULT_GAMES)
            self.assertIn(payload["variant"], payload["match_key"])
            self.assertTrue(
                all(game["variant"] == payload["variant"] for game in payload["games"])
            )

    def test_a_variant_without_an_opponent_is_merged_unplayed(self):
        self.write("incoming/big.py", SAMPLE_BOT)
        self.write("players/alice/big.py", SAMPLE_BOT)
        self.changed.write_text("players/alice/big.py\n", "utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 0)
        payload = self.payloads()[0]
        self.assertEqual(payload["variant"], "big")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["games"], [])
        self.assertIsNone(payload["opponent"])
        self.assertTrue(any("no registered opponent" in w for w in payload["warnings"]))

    def test_one_pr_keeps_the_same_opponent_across_commits(self):
        from arena.daily import match_seed

        roster = ["alice", "bob", "carol", "dave"]
        drawn = {pick_opponent(roster, "alice", match_seed(42, f"c{i}")) for i in range(10)}
        self.assertEqual(len(drawn), 1, "one PR must face exactly one opponent")

        # Commit-keyed seeds are what allowed the exploit: they drift on every push.
        drifted = {pick_opponent(roster, "alice", f"commit:{i}") for i in range(20)}
        self.assertGreater(len(drifted), 1)

    def test_draw_is_uniform_over_the_rating_axis(self):
        # Cells are 250 / 500 / 250 wide over [1000, 2000]: the crowded middle
        # is drawn about half the time, the two ends about a quarter each.
        roster = ["alice", "low", "mid", "high"]
        ratings = {"low": 1000.0, "mid": 1500.0, "high": 2000.0}
        counts = {"low": 0, "mid": 0, "high": 0}
        for i in range(600):
            counts[pick_opponent(roster, "alice", f"s{i}", ratings)] += 1
        self.assertGreater(counts["mid"], 240)
        self.assertLess(counts["mid"], 360)
        self.assertGreater(counts["low"], 100)
        self.assertGreater(counts["high"], 100)

    def test_unrated_player_still_takes_part_at_the_default_rating(self):
        # carol has never played, so she sits at 1500 and is the top of the
        # range; she must still be reachable by the draw.
        roster = ["alice", "bob", "carol"]
        ratings = {"bob": 1200.0}
        picks = {pick_opponent(roster, "alice", f"d{i}", ratings) for i in range(200)}
        self.assertEqual(picks, {"bob", "carol"})

    def test_a_submission_that_is_not_utf8_is_reported_not_raised(self):
        # This used to abort the job before result.json existed, so the author
        # got no comment at all -- only a red run.
        (self.incoming / "main.py").write_bytes(b"\xff\xfe\x00m")
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 1)
        payload = self.payloads()[0]
        self.assertEqual(payload["status"], "rejected")
        self.assertTrue(any("UTF-8" in error for error in payload["errors"]))

    def test_a_rejection_names_every_touched_board(self):
        self.write("players/alice/renju.py", SAMPLE_BOT)
        (self.incoming / "renju.py").write_text(SAMPLE_BOT, "utf-8")
        (self.incoming / "main.py").write_bytes(b"\xff\xfe")
        self.changed.write_text(
            "players/alice/main.py\nplayers/alice/renju.py\n", "utf-8"
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.invoke()
        payloads = self.payloads()
        self.assertEqual({payload["variant"] for payload in payloads}, {"main", "renju"})
        self.assertTrue(all(payload["status"] == "rejected" for payload in payloads))

    def test_an_unreadable_opponent_does_not_break_the_pull_request(self):
        (self.root / "players" / "example-bot" / "main.py").write_bytes(b"\xff\xfe")
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 0, "the author is not at fault for a broken opponent")
        payload = self.payloads()[0]
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["games"], [])
        self.assertTrue(any("opponent" in w or "example-bot" in w for w in payload["warnings"]))

    def test_the_game_count_is_clamped(self):
        self.assertEqual(game_count(0), 1)
        self.assertEqual(game_count(-5), 1)
        self.assertEqual(game_count(4), 4)
        self.assertEqual(game_count(MAX_GAMES * 10), MAX_GAMES)

    def test_equal_ratings_do_not_collapse_to_one_opponent(self):
        roster = ["alice", "bob", "carol"]
        ratings = {"bob": 1500.0, "carol": 1500.0}
        picks = {pick_opponent(roster, "alice", f"e{i}", ratings) for i in range(40)}
        self.assertEqual(picks, {"bob", "carol"})

    def test_no_ratings_falls_back_to_the_roster(self):
        roster = ["alice", "bob", "carol"]
        picks = {pick_opponent(roster, "alice", f"u{i}", {}) for i in range(40)}
        self.assertEqual(picks, {"bob", "carol"})
        self.assertIsNone(pick_opponent(["alice"], "alice", "u0", {"alice": 1600.0}))

    def test_unreachable_endpoint_yields_no_ratings(self):
        self.assertEqual(
            fetch_ratings("http://127.0.0.1:1", MAIN, timeout_s=2), {}
        )

    def test_ratings_are_read_from_the_rankings_endpoint(self):
        import http.server
        import threading

        payload = {
            "players": [
                {"login": "Alice", "rating": 1610.5},
                {"login": "bob", "rating": 1490},
            ]
        }
        requested = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib callback name
                requested.append(self.path)
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # keep the test output clean
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            ratings = fetch_ratings(f"http://127.0.0.1:{server.server_port}", BIG)
        finally:
            server.shutdown()
            server.server_close()

        self.assertEqual(ratings, {"alice": 1610.5, "bob": 1490.0})
        # The ladder is part of the query: ratings from one board must never be
        # used to shape the draw on another.
        self.assertIn("variant=big", requested[0])

    def test_new_player_absent_from_base_is_accepted(self):
        import shutil

        shutil.rmtree(self.root / "players" / "alice")
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(self.payloads()[0]["status"], "ok")

    def test_missing_submitted_file_is_rejected(self):
        (self.incoming / "main.py").unlink()
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 1)
        self.assertTrue(
            any("could not be read" in e for e in self.payloads()[0]["errors"])
        )

    def test_rejected_pr_skips_the_match(self):
        self.changed.write_text("players/alice/helper.py\n", "utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = self.invoke()
        self.assertEqual(code, 1)
        payload = self.payloads()[0]
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["games"], [])
        self.assertTrue(payload["errors"])


if __name__ == "__main__":
    unittest.main()
