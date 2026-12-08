import unittest

from server.elo import apply_game, apply_series, expected_score


class EloTests(unittest.TestCase):
    def test_equal_ratings_expect_half(self):
        self.assertAlmostEqual(expected_score(1500, 1500), 0.5)

    def test_win_against_equal_opponent(self):
        rating, delta = apply_game(1500, 1500, 1.0)
        self.assertAlmostEqual(rating, 1508.0)
        self.assertAlmostEqual(delta, 8.0)

    def test_loss_against_equal_opponent(self):
        rating, delta = apply_game(1500, 1500, 0.0)
        self.assertAlmostEqual(rating, 1492.0)

    def test_draw_keeps_equal_ratings(self):
        rating, _ = apply_game(1500, 1500, 0.5)
        self.assertAlmostEqual(rating, 1500.0)

    def test_series_is_zero_sum_before_rounding(self):
        a, b, deltas = apply_series(1500, 1500, [1.0, 0.0, 0.5, 1.0])
        self.assertAlmostEqual(a + b, 3000.0)
        self.assertEqual(len(deltas), 4)

    def test_underdog_gains_more(self):
        _, delta = apply_game(1400, 1600, 1.0)
        self.assertGreater(delta, 8.0)


if __name__ == "__main__":
    unittest.main()
