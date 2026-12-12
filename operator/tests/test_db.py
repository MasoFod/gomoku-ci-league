import sqlite3
import tempfile
import unittest
from pathlib import Path

from server.db import Database, DuplicateMatch, challenger_score


def make_payload(
    key="m1",
    challenger="alice",
    opponent="bob",
    winner="black",
    pr=1,
    kind="daily",
    status="ok",
    variant="main",
):
    games = []
    if status == "ok":
        games = [
            {
                "black": challenger,
                "white": opponent,
                "winner": winner,
                "reason": "five_in_a_row",
                "moves": [{"color": "black", "x": 0, "y": 0}],
            },
            {
                "black": opponent,
                "white": challenger,
                "winner": "white" if winner == "black" else "black",
                "reason": "five_in_a_row",
                "moves": [],
            },
        ]
    return {
        "match_key": key,
        "kind": kind,
        "variant": variant,
        "pr_number": pr,
        "challenger": challenger,
        "opponent": opponent,
        "score": 2.0,
        "games": games,
        "commit": "abc",
        "status": status,
        "created_at": "2026-01-01T00:00:00+00:00",
    }


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "test.db")

    def tearDown(self):
        self._tmp.cleanup()

    def rating(self, login, variant="main"):
        row = self.db.connect().execute(
            "SELECT rating FROM players WHERE login = ? AND variant = ?",
            (login, variant),
        ).fetchone()
        return row["rating"] if row else None

    def test_game_scores_are_challenger_centric(self):
        game = {"black": "alice", "white": "bob", "winner": "white"}
        self.assertEqual(challenger_score(game, "alice"), 0.0)
        self.assertEqual(challenger_score(game, "bob"), 1.0)
        self.assertEqual(challenger_score({**game, "winner": None}, "alice"), 0.5)

    def test_first_match_updates_both_ratings(self):
        summary = self.db.record(make_payload())
        self.assertTrue(summary["scored"])
        self.assertGreater(self.rating("alice"), 1508.0)
        self.assertLess(self.rating("bob"), 1492.0)
        self.assertAlmostEqual(self.rating("alice") + self.rating("bob"), 3000.0)

    def test_duplicate_key_is_rejected(self):
        self.db.record(make_payload())
        with self.assertRaises(DuplicateMatch):
            self.db.record(make_payload())

    def test_unsettled_match_can_be_replayed(self):
        first = self.db.record(make_payload(key="m1", status="infra"))
        self.assertFalse(first["scored"])
        self.assertEqual(first["reason"], "not_ok")
        self.assertIsNone(self.rating("alice"))

        second = self.db.record(make_payload(key="m1"))
        self.assertTrue(second["scored"])
        self.assertEqual(second["reason"], "ok")
        self.assertGreater(self.rating("alice"), 1500.0)
        self.assertLess(self.rating("bob"), 1500.0)

        with self.assertRaises(DuplicateMatch):
            self.db.record(make_payload(key="m1"))

    def test_second_commit_of_same_pr_does_not_score(self):
        self.db.record(make_payload(key="m1", pr=7))
        settled = self.rating("alice")
        summary = self.db.record(make_payload(key="m2", pr=7))
        self.assertFalse(summary["scored"])
        self.assertEqual(summary["reason"], "duplicate_pr")
        self.assertEqual(self.rating("alice"), settled)

    def test_daily_cap_limits_scored_prs(self):
        for pr in (1, 2, 3):
            self.db.record(make_payload(key=f"k{pr}", pr=pr))
        summary = self.db.record(make_payload(key="k4", pr=4))
        self.assertFalse(summary["scored"])
        self.assertEqual(summary["reason"], "daily_cap")

    def test_rejected_pr_is_logged_but_not_scored(self):
        summary = self.db.record(make_payload(status="rejected"))
        self.assertFalse(summary["scored"])
        self.assertEqual(summary["reason"], "not_ok")
        self.assertIsNone(self.rating("alice"))

    def test_leaderboard_is_sorted_by_rating(self):
        self.db.record(make_payload(key="m1", challenger="alice"))
        self.db.record(make_payload(key="m2", challenger="carol", opponent="dave"))
        board = self.db.leaderboard()
        self.assertEqual(board[0]["login"] in {"alice", "carol"}, True)

    def test_old_dispatch_log_gains_an_author_column(self):
        legacy = Path(self._tmp.name) / "legacy.db"
        conn = sqlite3.connect(legacy)
        conn.execute(
            "CREATE TABLE dispatches (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " delivery_id TEXT UNIQUE, pr_number INTEGER NOT NULL, head_sha TEXT,"
            " action TEXT, status TEXT NOT NULL, reason TEXT, created_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO dispatches (delivery_id, pr_number, status, reason, created_at)"
            " VALUES ('old', 1, 'dispatched', 'ok', '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()
        conn.close()

        db = Database(legacy)
        columns = {row["name"] for row in db.connect().execute("PRAGMA table_info(dispatches)")}
        self.assertIn("author", columns)
        # Historical rows predate the quota and must not be retroactively counted.
        self.assertEqual(db.dispatches_today("alice"), 0)
        db.record_dispatch("new", 2, "sha", "opened", "dispatched", "ok", "alice")
        self.assertEqual(db.dispatches_today("alice"), 1)

    def test_fewest_games_lists_unplayed_first(self):
        self.db.record(make_payload())
        names = self.db.fewest_games(10)
        self.assertEqual(names, ["bob", "alice"])

    def test_a_match_only_touches_its_own_ladder(self):
        self.db.record(make_payload(key="m1", variant="main"))
        self.assertGreater(self.rating("alice", "main"), 1500.0)
        self.assertIsNone(self.rating("alice", "renju"))
        self.assertEqual(self.db.leaderboard(variant="renju"), [])
        self.assertEqual(self.db.fewest_games(10, variant="renju"), [])

    def test_one_pr_scores_once_per_variant(self):
        self.db.record(make_payload(key="k1", pr=7, variant="main"))
        second = self.db.record(make_payload(key="k2", pr=7, variant="big"))
        self.assertTrue(second["scored"], "a different board is a different match")
        repeat = self.db.record(make_payload(key="k3", pr=7, variant="main"))
        self.assertFalse(repeat["scored"])
        self.assertEqual(repeat["reason"], "duplicate_pr")

    def test_old_players_table_becomes_the_main_ladder(self):
        legacy = Path(self._tmp.name) / "legacy_players.db"
        conn = sqlite3.connect(legacy)
        conn.execute(
            "CREATE TABLE players (login TEXT PRIMARY KEY, rating REAL NOT NULL,"
            " games INTEGER NOT NULL DEFAULT 0, wins INTEGER NOT NULL DEFAULT 0,"
            " draws INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0,"
            " first_seen TEXT NOT NULL, last_played TEXT)"
        )
        conn.execute(
            "INSERT INTO players VALUES ('alice', 1610.0, 3, 2, 0, 1,"
            " '2026-01-01T00:00:00+00:00', '2026-01-02T00:00:00+00:00')"
        )
        conn.commit()
        conn.close()

        db = Database(legacy)
        board = db.leaderboard(variant="main")
        self.assertEqual(len(board), 1)
        self.assertEqual(board[0]["login"], "alice")
        self.assertEqual(board[0]["rating"], 1610.0)
        self.assertEqual(board[0]["games"], 3)
        self.assertEqual(db.leaderboard(variant="big"), [])

    def test_old_matches_table_gains_a_variant_column(self):
        legacy = Path(self._tmp.name) / "legacy_matches.db"
        conn = sqlite3.connect(legacy)
        conn.execute(
            "CREATE TABLE matches (match_key TEXT PRIMARY KEY, kind TEXT NOT NULL,"
            " pr_number INTEGER, challenger TEXT NOT NULL, opponent TEXT NOT NULL,"
            " score REAL NOT NULL, games_json TEXT NOT NULL, commit_sha TEXT,"
            " status TEXT NOT NULL, reason TEXT NOT NULL,"
            " scored INTEGER NOT NULL DEFAULT 0, created_at TEXT,"
            " recorded_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO matches VALUES ('old', 'daily', 1, 'alice', 'bob', 1.0, '[]',"
            " 'sha', 'ok', 'ok', 1, '2026-01-01T00:00:00+00:00',"
            " '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()
        conn.close()

        db = Database(legacy)
        rows = db.recent_matches(10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["variant"], "main")

    def test_player_record_carries_the_ladder_rank(self):
        self.db.record(make_payload())
        alice = self.db.player("alice")
        self.assertEqual(alice["login"], "alice")
        self.assertEqual(alice["rank"], 1)
        self.assertEqual(alice["games"], 2)
        self.assertEqual(self.db.player("bob")["rank"], 2)
        self.assertIsNone(self.db.player("nobody"))
        self.assertIsNone(self.db.player("alice", variant="renju"))

    def test_player_boards_lists_only_the_ladders_played(self):
        self.db.record(make_payload(key="m1", variant="main"))
        self.db.record(make_payload(key="m2", variant="big"))
        self.assertEqual(
            [board["variant"] for board in self.db.player_boards("alice")],
            ["big", "main"],
        )
        self.assertEqual(self.db.player_boards("nobody"), [])

    def test_concurrent_submissions_of_one_key_do_not_raise(self):
        # The duplicate check and the insert used to be a deferred transaction,
        # so two submitters could both read "nothing here" and the loser got a
        # 500 from the primary key instead of a 409.
        import threading

        unexpected = []
        scored = []

        def submit():
            try:
                summary = self.db.record(make_payload())
                scored.append(summary)
            except DuplicateMatch:
                pass
            except Exception as exc:  # noqa: BLE001 - the test asserts on it
                unexpected.append(exc)

        threads = [threading.Thread(target=submit) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(unexpected, [])
        self.assertEqual(len(scored), 1, "exactly one submitter may win")
        rows = self.db.connect().execute(
            "SELECT COUNT(*) FROM matches WHERE match_key = 'm1'"
        ).fetchone()[0]
        self.assertEqual(rows, 1)

    def test_a_malformed_game_row_does_not_break_the_player_page(self):
        self.db.record(make_payload())
        self.db.connect().execute(
            "UPDATE matches SET games_json = 'not json' WHERE match_key = 'm1'"
        )
        matches = self.db.player_matches("alice")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["games"], 0)

    def test_a_winner_that_is_not_a_side_scores_as_a_loss(self):
        self.assertEqual(challenger_score({"winner": ["x"]}, "alice"), 0.0)
        self.assertEqual(challenger_score({"winner": "alice"}, "alice"), 0.0)
        self.assertEqual(challenger_score({}, "alice"), 0.5)

    def test_player_matches_are_scored_from_the_named_side(self):
        # make_payload sweeps both games for the challenger, so the two players
        # must read opposite scores: the stored score belongs to alice alone.
        self.db.record(make_payload())
        alice = self.db.player_matches("alice")
        bob = self.db.player_matches("bob")
        self.assertEqual(len(alice), 1)
        self.assertEqual(alice[0]["opponent"], "bob")
        self.assertEqual(alice[0]["games"], 2)
        self.assertEqual(alice[0]["points"], 2.0)
        self.assertEqual(bob[0]["challenger"], "alice")
        self.assertEqual(bob[0]["games"], 2)
        self.assertEqual(bob[0]["points"], 0.0)
        self.assertNotIn("games_json", alice[0])
        self.assertEqual(self.db.player_matches("alice", variant="renju"), [])
        self.assertEqual(self.db.player_matches("nobody"), [])


if __name__ == "__main__":
    unittest.main()
