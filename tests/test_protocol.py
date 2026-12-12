import unittest

from arena.protocol import MAX_OUTPUT_BYTES, parse_move


class ParseMoveTests(unittest.TestCase):
    def test_accepts_two_decimal_integers(self):
        self.assertEqual(parse_move("7 7\n"), (7, 7))
        self.assertEqual(parse_move("0 14"), (0, 14))
        self.assertEqual(parse_move("  3\t4  \n"), (3, 4))

    def test_rejects_what_the_readme_calls_a_violation(self):
        # int() is more forgiving than the contract: it reads underscores and
        # non-ASCII digits, so a strict parser has to be a regex.
        for raw in ("", "\n", "7", "7 8 9", "x y", "1_0 0", "\u0665 \u0665", "+5 5", "7.0 8"):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_move(raw))

    def test_a_negative_coordinate_is_a_violation_not_an_illegal_move(self):
        self.assertIsNone(parse_move("-1 -1"))

    def test_rejects_a_line_over_the_byte_budget(self):
        self.assertIsNone(parse_move("7 7" + " " * MAX_OUTPUT_BYTES))

    def test_rejects_multibyte_output_that_fits_in_characters(self):
        # MAX_OUTPUT_BYTES is a byte count; four-byte characters used to slip
        # through a len() check that counted characters.
        self.assertIsNone(parse_move("7 7" + "\U0001F600" * MAX_OUTPUT_BYTES))


if __name__ == "__main__":
    unittest.main()
