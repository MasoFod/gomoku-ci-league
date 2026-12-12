import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from arena.local import _load, main

# Plays the corner, which no opening in the book touches, so the fixture never
# loses to a stone it was not told about and a series stays short.
SAMPLE_BOT = (
    "import sys\n"
    "sys.stdin.readline()  # start\n"
    "sys.stdin.readline()  # opening\n"
    "for _ in sys.stdin:\n"
    "    sys.stdout.write('0 0' + chr(10))\n"
    "    sys.stdout.flush()\n"
)


class LocalRunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.first = self.root / "alice" / "main.py"
        self.second = self.root / "bob" / "main.py"
        for path in (self.first, self.second):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(SAMPLE_BOT, "utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def run_main(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([str(self.first), str(self.second), *extra])
        return code, out.getvalue()

    def test_a_series_runs_and_reports_a_score(self):
        code, output = self.run_main("--games", "2", "--seed", "1")
        self.assertEqual(code, 0)
        self.assertIn("score", output)
        self.assertIn("alice", output)

    def test_quiet_skips_the_per_game_verdicts(self):
        code, output = self.run_main("--games", "2", "--seed", "1", "--quiet")
        self.assertEqual(code, 0)
        self.assertNotIn("(B)", output)
        self.assertIn("score", output)

    def test_the_label_comes_from_the_directory(self):
        # Two files in the same directory would otherwise share a label and make
        # the log unreadable.
        self.assertEqual(_load(self.first).label, "alice")
        self.assertEqual(_load(self.second).label, "bob")

    def test_a_missing_program_is_a_clear_exit(self):
        with self.assertRaises(SystemExit) as caught:
            _load(self.root / "nobody" / "main.py")
        self.assertIn("not found", str(caught.exception))

    def test_the_same_seed_replays_the_same_openings(self):
        def openings(output):
            return [line.split("opening ", 1)[1] for line in output.splitlines() if "opening " in line]

        _, first = self.run_main("--games", "2", "--seed", "5")
        _, second = self.run_main("--games", "2", "--seed", "5")
        self.assertEqual(openings(first), openings(second))
        self.assertEqual(len(openings(first)), 2)


if __name__ == "__main__":
    unittest.main()
