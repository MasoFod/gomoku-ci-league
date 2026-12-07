import tempfile
import unittest
from pathlib import Path

from arena import validate


class ValidateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, relative: str, body: str) -> str:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, "utf-8")
        return relative

    def test_accepts_valid_player(self):
        rel = self.write("players/alice/main.py", "import sys\nprint('ok')\n")
        warnings, errors = validate.validate(self.root, "alice", [rel])
        self.assertEqual(errors, [])

    def test_rejects_foreign_directory(self):
        rel = self.write("players/bob/main.py", "print(1)\n")
        _, errors = validate.validate(self.root, "alice", [rel])
        self.assertTrue(any("must be exactly your GitHub login" in e for e in errors))

    def test_rejects_extra_files(self):
        rel = self.write("players/alice/helper.py", "print(1)\n")
        _, errors = validate.validate(self.root, "alice", [rel])
        self.assertTrue(errors)

    def test_rejects_traversal(self):
        rel = self.write("players/alice/main.py", "print(1)\n")
        _, errors = validate.validate(self.root, "alice", [rel, "../../etc/passwd"])
        self.assertTrue(any("path traversal" in e for e in errors))

    def test_rejects_third_party_import(self):
        rel = self.write("players/alice/main.py", "import numpy\n")
        _, errors = validate.validate(self.root, "alice", [rel])
        self.assertTrue(any("standard library" in e for e in errors))

    def test_rejects_syntax_error(self):
        rel = self.write("players/alice/main.py", "def broken(:\n")
        _, errors = validate.validate(self.root, "alice", [rel])
        self.assertTrue(any("syntax error" in e for e in errors))

    def test_rejects_empty_change(self):
        _, errors = validate.validate(self.root, "alice", [])
        self.assertEqual(errors, ["no files changed"])

    def test_rejects_case_variant_of_login(self):
        # players/Alice next to players/alice would be two ratings for one account.
        rel = self.write("players/Alice/main.py", "print(1)\n")
        _, errors = validate.validate(self.root, "alice", [rel])
        self.assertTrue(any("exactly your GitHub login" in e for e in errors))

    def test_rejects_escape_modules(self):
        for module in ("socket", "subprocess", "ctypes", "multiprocessing"):
            rel = self.write("players/alice/main.py", f"import {module}\n")
            _, errors = validate.validate(self.root, "alice", [rel])
            self.assertTrue(
                any("not available to players" in e for e in errors), module
            )

    def test_rejects_escape_calls(self):
        cases = [
            "import os\nos.system('id')\n",
            "import os\nos.execv('/bin/sh', [])\n",
            "open('/etc/passwd')\n",
            "eval('1')\n",
        ]
        for body in cases:
            rel = self.write("players/alice/main.py", body)
            _, errors = validate.validate(self.root, "alice", [rel])
            self.assertTrue(errors, body)

    def test_allows_ordinary_standard_library_use(self):
        body = "import sys\nimport os\nprint(os.getpid())\nsys.exit(0)\n"
        rel = self.write("players/alice/main.py", body)
        _, errors = validate.validate(self.root, "alice", [rel])
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
