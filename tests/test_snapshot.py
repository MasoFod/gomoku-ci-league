import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

from arena import snapshot
from arena.daily import load_ratings, pick_opponent
from arena.league import roster_from
from arena.variants import get as variant

MAIN = variant("main")

# The shape server/snapshot.py writes, including two entries a hand-edited file
# could contain: a login with a rating but no game count, and a bad rating.
SNAPSHOT = {
    "schema": 1,
    "updated_at": "2026-12-11T08:00:00+00:00",
    "variants": {
        "main": {
            "Alice": {"rating": 1610.5, "games": 12},
            "Bob": {"rating": 1490.0, "games": 3},
            "carol": {"rating": 1500.0, "games": 0},
            "broken": {"rating": "high"},
        },
        "big": {},
    },
}


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "ratings.json"
        self.path.write_text(json.dumps(SNAPSHOT), "utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_ratings_are_keyed_by_lower_cased_login(self):
        # pick_opponent() looks names up case-insensitively; the file keeps the
        # spelling GitHub uses.
        self.assertEqual(
            snapshot.ratings(SNAPSHOT, "main"),
            {"alice": 1610.5, "bob": 1490.0, "carol": 1500.0},
        )

    def test_top_rated_mirrors_the_rankings_endpoint(self):
        self.assertEqual(snapshot.top_rated(SNAPSHOT, "main", 2), ["Alice", "carol"])
        self.assertEqual(snapshot.top_rated(SNAPSHOT, "big", 8), [])

    def test_thinnest_mirrors_the_playoff_endpoint(self):
        # Fewest games first, so the player who never played leads.
        self.assertEqual(snapshot.thinnest(SNAPSHOT, "main", 2), ["carol", "Bob"])

    def test_a_snapshot_that_is_not_one_is_refused(self):
        self.path.write_text('{"players": []}', "utf-8")
        with self.assertRaises(ValueError):
            snapshot.read(self.path)

    def test_a_newer_schema_is_refused_rather_than_misread(self):
        # The module promises to degrade to "no ratings" instead of guessing.  A
        # reader that ignored ``schema`` would parse a v2 file as if it were v1.
        payload = dict(SNAPSHOT, schema=2)
        self.path.write_text(json.dumps(payload), "utf-8")
        with self.assertRaises(ValueError):
            snapshot.read(self.path)

    def test_a_missing_schema_is_refused(self):
        payload = {key: value for key, value in SNAPSHOT.items() if key != "schema"}
        self.path.write_text(json.dumps(payload), "utf-8")
        with self.assertRaises(ValueError):
            snapshot.read(self.path)

    def test_a_boolean_is_not_a_game_count(self):
        # ``isinstance(True, int)`` is true, so ``games: true`` used to rank as
        # one game and win ties it should have lost.
        payload = {
            "schema": 1,
            "variants": {"main": {"alice": {"rating": 1500.0, "games": True}}},
        }
        self.assertEqual(snapshot.rows(payload, "main"), [])

    def test_a_broken_snapshot_falls_back_to_the_api(self):
        self.path.write_text('{"schema": 2, "variants": {}}', "utf-8")
        self.assertEqual(load_ratings(self.path, "", MAIN), {})

    def test_the_draw_reads_the_snapshot_before_the_api(self):
        # The endpoint here cannot answer, so anything but an empty mapping
        # proves the file was used.
        ratings = load_ratings(self.path, "http://127.0.0.1:1", MAIN)
        self.assertEqual(ratings["alice"], 1610.5)
        # A snapshot still has to produce a real, distinctly-cased opponent name.
        for attempt in range(5):
            opponent = pick_opponent(["Alice", "Bob", "carol"], "dave", f"s{attempt}", ratings)
            self.assertIn(opponent, {"Alice", "Bob", "carol"})

    def test_a_missing_snapshot_falls_back_to_the_api(self):
        served = []
        payload = {"players": [{"login": "alice", "rating": 1700.0}]}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib callback name
                served.append(self.path)
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            ratings = load_ratings(
                Path(self._tmp.name) / "absent.json",
                f"http://127.0.0.1:{server.server_port}",
                MAIN,
            )
        finally:
            server.shutdown()
            server.server_close()

        self.assertEqual(ratings, {"alice": 1700.0})
        self.assertTrue(served, "the fallback has to be a real request")

    def test_tournament_rosters_come_from_the_snapshot(self):
        self.assertEqual(roster_from(SNAPSHOT, "masters", 2, "main"), ["Alice", "carol"])
        self.assertEqual(roster_from(SNAPSHOT, "playoff", 8, "main"), ["carol", "Bob", "Alice"])


if __name__ == "__main__":
    unittest.main()
