import random
import unittest

import arena.referee as referee_module
from arena import variants
from arena.protocol import (
    REASON_CRASH,
    REASON_DOUBLE_THREE,
    REASON_FIVE,
    REASON_ILLEGAL,
    REASON_INFRA,
    REASON_OVERLINE,
    REASON_PROTOCOL,
    REASON_TIMEOUT,
)
from arena.referee import play_game, play_series, summarise
from arena.sandbox import PlayerSource, Sandbox


def scripted(label: str, moves) -> PlayerSource:
    """A player that replays a fixed list of moves."""
    body = "\n".join(
        [
            "import sys",
            f"MOVES = {list(moves)!r}",
            "sys.stdin.readline()  # start",
            "sys.stdin.readline()  # opening",
            "for x, y in MOVES:",
            "    if not sys.stdin.readline():",
            "        break",
            "    sys.stdout.write(str(x) + ' ' + str(y) + chr(10))",
            "    sys.stdout.flush()",
        ]
    )
    return PlayerSource(label, body + "\n")


def raw(label: str, body: str) -> PlayerSource:
    return PlayerSource(label, body)


class RefereeTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = Sandbox(mode="local")

    def tearDown(self):
        self.sandbox.close()

    def test_black_wins_with_five(self):
        black = scripted("black-bot", [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)])
        white = scripted("white-bot", [(0, 1), (1, 1), (2, 1), (3, 1)])
        result = play_game(black, white, self.sandbox)
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_FIVE)
        self.assertEqual(len(result.moves), 9)

    def test_illegal_move_loses(self):
        black = scripted("black-bot", [(5, 5)] * 300)
        white = scripted("white-bot", [(5, 5)])
        result = play_game(black, white, self.sandbox)
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_ILLEGAL)

    def test_garbage_output_loses(self):
        black = scripted("black-bot", [(5, 5)] * 300)
        # Stay alive after the bad line: a player that exits first is a crash,
        # and the test would then race the pipe instead of the protocol.
        white = raw(
            "white-bot",
            "import sys\n"
            "sys.stdin.readline()  # start\n"
            "sys.stdin.readline()  # opening\n"
            "print('hello there')\n"
            "sys.stdout.flush()\n"
            "sys.stdin.readline()\n",
        )
        result = play_game(black, white, self.sandbox)
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_PROTOCOL)

    def test_exit_loses(self):
        black = scripted("black-bot", [(5, 5)] * 300)
        white = raw("white-bot", "import sys\nsys.stdin.readline()\nsys.stdin.readline()\n")
        result = play_game(black, white, self.sandbox)
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_CRASH)

    def test_timeout_loses(self):
        original = referee_module.STEP_TIMEOUT_MS
        original_startup = referee_module.STARTUP_TIMEOUT_MS
        referee_module.STEP_TIMEOUT_MS = 250
        referee_module.STARTUP_TIMEOUT_MS = 2_000
        try:
            black = scripted("black-bot", [(0, 0), (2, 0), (4, 0), (6, 0), (8, 0)])
            # Answers once, then hangs: a miss on the *first* move is attributed
            # to the sandbox instead (see the infra tests below).
            white = raw(
                "white-bot",
                "import sys, time\n"
                "sys.stdin.readline()  # start\n"
                "sys.stdin.readline()  # opening\n"
                "sys.stdin.readline()  # black's first move\n"
                "sys.stdout.write('1 1' + chr(10)); sys.stdout.flush()\n"
                "sys.stdin.readline()\n"
                "time.sleep(5)\n",
            )
            result = play_game(black, white, self.sandbox)
        finally:
            referee_module.STEP_TIMEOUT_MS = original
            referee_module.STARTUP_TIMEOUT_MS = original_startup
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_TIMEOUT)

    def test_first_move_timeout_is_not_charged_to_the_player(self):
        # The wide first-move window also covers container boot, so a miss there
        # cannot be attributed to the program: the series replays it instead.
        original = referee_module.STARTUP_TIMEOUT_MS
        referee_module.STARTUP_TIMEOUT_MS = 100
        try:
            black = scripted("black-bot", [(5, 5)] * 300)
            sleepy = raw("sleepy-bot", "import time\ntime.sleep(5)\n")
            result = play_game(black, sleepy, self.sandbox)
        finally:
            referee_module.STARTUP_TIMEOUT_MS = original
        self.assertIsNone(result.winner)
        self.assertEqual(result.reason, REASON_INFRA)

    def test_slow_startup_is_tolerated(self):
        # A container can take ~1s to come up; that must not cost the player the game.
        black = scripted("black-bot", [(5, 5)] * 300)
        slow = raw(
            "slow-bot",
            "\n".join(
                [
                    "import sys, time",
                    "time.sleep(1.5)",
                    "sys.stdin.readline()  # start",
                    "sys.stdin.readline()  # opening",
                    "for x, y in [(5, 5)] * 300:",
                    "    if not sys.stdin.readline():",
                    "        break",
                    "    sys.stdout.write(str(x) + ' ' + str(y) + chr(10))",
                    "    sys.stdout.flush()",
                ]
            )
            + "\n",
        )
        result = play_game(black, slow, self.sandbox)
        self.assertNotEqual(result.reason, REASON_TIMEOUT)

    def test_stdout_flood_cannot_grow_the_referee(self):
        black = scripted("black-bot", [(5, 5)] * 300)
        flood = raw(
            "flood-bot",
            "import sys\nsys.stdin.readline()\nsys.stdin.readline()\n"
            "while True:\n    sys.stdout.write('x' * 500 + chr(10))\n",
        )
        result = play_game(black, flood, self.sandbox)
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_PROTOCOL)

    def test_overlong_line_loses_without_buffering(self):
        # A player that writes a huge line with no newline used to be buffered in
        # full by the referee; the size limit has to bite while reading.
        black = scripted("black-bot", [(5, 5)] * 300)
        flood = raw(
            "flood-bot",
            "import sys\nsys.stdin.readline()\nsys.stdin.readline()\n"
            "sys.stdout.write('x' * 100000)\nsys.stdout.flush()\n",
        )
        result = play_game(black, flood, self.sandbox)
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_PROTOCOL)

    def test_only_the_slow_player_runs_out_of_time(self):
        # Each side owns a bank, so burning the clock cannot make the fast player
        # lose: black spends 0.25s a move against a 0.4s bank.
        original_bank = referee_module.PLAYER_TIME_MS
        original_step = referee_module.STEP_TIMEOUT_MS
        referee_module.PLAYER_TIME_MS = 400
        referee_module.STEP_TIMEOUT_MS = 5_000
        try:
            black = raw(
                "slow-bot",
                "\n".join(
                    [
                        "import sys, time",
                        "sys.stdin.readline()  # start",
                        "sys.stdin.readline()  # opening",
                        "for x in range(15):",
                        "    if not sys.stdin.readline():",
                        "        break",
                        "    time.sleep(0.25)",
                        "    sys.stdout.write(str(x) + ' 0' + chr(10))",
                        "    sys.stdout.flush()",
                    ]
                )
                + "\n",
            )
            white = scripted("fast-bot", [(0, 1), (1, 1), (2, 1), (3, 1), (4, 1)])
            result = play_game(black, white, self.sandbox)
        finally:
            referee_module.PLAYER_TIME_MS = original_bank
            referee_module.STEP_TIMEOUT_MS = original_step
        self.assertEqual(result.winner, "white")
        self.assertEqual(result.reason, REASON_TIMEOUT)
        self.assertLessEqual(len(result.moves), 4)

    def test_series_alternates_colours(self):
        a = scripted("same", [(7, 7)])
        b = scripted("same", [(7, 8)])
        black_a = play_game(a, b, self.sandbox)
        black_b = play_game(b, a, self.sandbox)
        self.assertEqual(black_a.black, "same")
        self.assertEqual(black_b.black, "same")
        self.assertEqual(summarise([black_a, black_b]), (1.0, 1, 1))

    def test_opening_is_placed_and_reported(self):
        black = scripted("black-bot", [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)])
        white = scripted("white-bot", [(0, 1), (1, 1), (2, 1), (3, 1)])
        result = play_game(black, white, self.sandbox, opening=((7, 7), (8, 8)))
        self.assertEqual(
            [move.to_dict() for move in result.opening],
            [
                {"color": "black", "x": 7, "y": 7},
                {"color": "white", "x": 8, "y": 8},
            ],
        )
        # The players' record holds only what they chose; the opening is separate.
        self.assertEqual(len(result.moves), 9)
        payload = result.to_dict()
        self.assertEqual(payload["opening"], [m.to_dict() for m in result.opening])
        self.assertEqual(payload["moves"][0], {"color": "black", "x": 0, "y": 0})

    def test_opening_stone_cannot_be_played_again(self):
        black = scripted("black-bot", [(7, 7)])
        white = scripted("white-bot", [(0, 1)])
        result = play_game(black, white, self.sandbox, opening=((7, 7), (8, 8)))
        self.assertEqual(result.winner, "white")
        self.assertEqual(result.reason, REASON_ILLEGAL)

    def test_opening_is_announced_to_the_players(self):
        # The player only wins when the line it receives is exactly what the
        # referee placed; any other shape of the message is a protocol violation.
        body = (
            "import sys\n"
            "start = sys.stdin.readline().split()\n"
            "opening = sys.stdin.readline().split()\n"
            "ok = start == ['start', 'black', '15', 'free'] and opening == "
            "['opening', '7', '7', '8', '8']\n"
            "for y in range(5):\n"
            "    sys.stdin.readline()\n"
            "    sys.stdout.write(('1 %d' % y) if ok else 'nope')\n"
            "    sys.stdout.write(chr(10))\n"
            "    sys.stdout.flush()\n"
        )
        white = scripted("white-bot", [(0, 8), (2, 8), (3, 8), (4, 8)])
        result = play_game(
            raw("wire-bot", body), white, self.sandbox, opening=((7, 7), (8, 8))
        )
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_FIVE)

    def test_an_empty_opening_still_sends_the_line(self):
        body = (
            "import sys\n"
            "sys.stdin.readline()\n"
            "opening = sys.stdin.readline().split()\n"
            "sys.stdout.write('ok' if opening == ['opening'] else 'nope')\n"
            "sys.stdout.write(chr(10))\n"
            "sys.stdout.flush()\n"
            "sys.stdin.readline()\n"
        )
        black = raw("empty-bot", body)
        white = scripted("white-bot", [(0, 1)])
        result = play_game(black, white, self.sandbox)
        self.assertEqual((result.winner, result.reason), ("white", REASON_PROTOCOL))
        self.assertEqual(result.opening, [])

    def test_broken_openings_are_refused_before_anything_runs(self):
        player = scripted("bot", [(0, 0)])
        for broken in (((7, 7),), ((7, 7), (7, 7)), ((7, 7), (15, 0))):
            with self.subTest(opening=broken):
                with self.assertRaises(ValueError):
                    play_game(player, player, self.sandbox, opening=broken)

    def test_series_plays_each_opening_from_both_sides(self):
        a = scripted("a", [(1, 0), (2, 0), (3, 0), (4, 0), (5, 0)])
        b = scripted("b", [(1, 1), (2, 1), (3, 1), (4, 1)])
        results = play_series(a, b, self.sandbox, games=4, rng=random.Random(0))
        self.assertEqual(len(results), 4)
        self.assertEqual(results[0].opening, results[1].opening)
        self.assertEqual(results[2].opening, results[3].opening)
        for pair in (results[0:2], results[2:4]):
            self.assertEqual({result.black for result in pair}, {"a", "b"})

    def test_the_variant_reaches_the_players_and_the_result(self):
        body = (
            "import sys\n"
            "start = sys.stdin.readline().split()\n"
            "sys.stdin.readline()  # opening\n"
            "ok = start == ['start', 'black', '20', 'renju']\n"
            "for y in range(5):\n"
            "    sys.stdin.readline()\n"
            "    sys.stdout.write(('1 %d' % y) if ok else 'nope')\n"
            "    sys.stdout.write(chr(10))\n"
            "    sys.stdout.flush()\n"
        )
        white = scripted("white-bot", [(0, 8), (2, 8), (3, 8), (4, 8)])
        rules = variants.get("big_renju")
        result = play_game(
            raw("wire-bot", body), white, self.sandbox, variant=rules
        )
        self.assertEqual(result.variant, "big_renju")
        self.assertEqual(result.to_dict()["variant"], "big_renju")
        self.assertEqual((result.winner, result.reason), ("black", REASON_FIVE))

    def test_a_players_stderr_rides_along_with_the_verdict(self):
        # stderr never affects the outcome, but it is the only place a player can
        # see its own traceback, so the tail is kept for the pull request comment.
        black = scripted("black-bot", [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)])
        white = raw(
            "white-bot",
            "import sys\n"
            "sys.stderr.write('boom\\n')\n"
            "sys.stderr.flush()\n"
            "sys.stdin.readline()\n"
            "sys.stdin.readline()\n"
            "for _ in sys.stdin:\n"
            "    sys.stdout.write('0 1' + chr(10))\n"
            "    sys.stdout.flush()\n",
        )
        result = play_game(black, white, self.sandbox)
        self.assertEqual(result.winner, "black")
        self.assertIn("boom", result.stderr.get("white", ""))
        self.assertNotIn("black", result.stderr, "a quiet player adds nothing")

    def test_stderr_is_bounded(self):
        noisy = raw(
            "noisy-bot",
            "import sys\n"
            "for _ in range(20000):\n"
            "    sys.stderr.write('x' * 100 + chr(10))\n"
            "sys.stderr.flush()\n"
            "sys.stdin.readline()\n"
            "sys.stdin.readline()\n"
            "for _ in sys.stdin:\n"
            "    sys.stdout.write('0 1' + chr(10))\n"
            "    sys.stdout.flush()\n",
        )
        black = scripted("black-bot", [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)])
        result = play_game(black, noisy, self.sandbox)
        self.assertLessEqual(len(result.stderr.get("white", "")), 800)

    def test_a_renju_forbidden_move_loses(self):
        # Black's fifth stone makes a live three across and down at once.
        black = scripted(
            "black-bot", [(3, 5), (4, 5), (5, 3), (5, 4), (5, 5)]
        )
        white = scripted("white-bot", [(0, 11), (1, 11), (2, 11), (3, 11)])
        result = play_game(
            black, white, self.sandbox, variant=variants.get("renju")
        )
        self.assertEqual(result.winner, "white")
        self.assertEqual(result.reason, REASON_DOUBLE_THREE)

    def test_renju_overline_loses_for_black(self):
        # Four in a row, then the far end of the gap, then the gap itself: the
        # sixth stone makes six in a row where a five would have won.
        black = scripted(
            "black-bot", [(2, 7), (3, 7), (4, 7), (5, 7), (7, 7), (6, 7)]
        )
        white = scripted("white-bot", [(0, 11), (2, 11), (4, 11), (6, 11), (8, 11)])
        result = play_game(
            black, white, self.sandbox, variant=variants.get("renju")
        )
        # Six in a row: not a five, and the referee scores the move as forbidden.
        self.assertEqual(result.winner, "white")
        self.assertEqual(result.reason, REASON_OVERLINE)


if __name__ == "__main__":
    unittest.main()
