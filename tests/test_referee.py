import unittest

import arena.referee as referee_module
from arena.protocol import (
    REASON_CRASH,
    REASON_FIVE,
    REASON_ILLEGAL,
    REASON_INFRA,
    REASON_PROTOCOL,
    REASON_TIMEOUT,
)
from arena.referee import play_game, summarise
from arena.sandbox import PlayerSource, Sandbox


def scripted(label: str, moves) -> PlayerSource:
    """A player that replays a fixed list of moves."""
    body = "\n".join(
        [
            "import sys",
            f"MOVES = {list(moves)!r}",
            "sys.stdin.readline()",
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
            "sys.stdin.readline()\n"
            "print('hello there')\n"
            "sys.stdout.flush()\n"
            "sys.stdin.readline()\n",
        )
        result = play_game(black, white, self.sandbox)
        self.assertEqual(result.winner, "black")
        self.assertEqual(result.reason, REASON_PROTOCOL)

    def test_exit_loses(self):
        black = scripted("black-bot", [(5, 5)] * 300)
        white = raw("white-bot", "import sys\nsys.stdin.readline()\n")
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
                "sys.stdin.readline()\n"
                "sys.stdin.readline()\n"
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
                    "sys.stdin.readline()",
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
            "import sys\nsys.stdin.readline()\n"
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
            "import sys\nsys.stdin.readline()\n"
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
                        "sys.stdin.readline()",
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


if __name__ == "__main__":
    unittest.main()
