import random
import unittest

from arena.board import BLACK, CELL_COUNT, SIZE, WHITE, Board
from arena.openings import BOOK, centre, plan, place, validate


class BookTests(unittest.TestCase):
    def test_every_opening_can_be_placed_on_every_board(self):
        for size in (15, 20):
            for opening in BOOK:
                with self.subTest(size=size, opening=opening):
                    validate(place(size, opening), size)

    def test_every_opening_leaves_black_to_move(self):
        for opening in BOOK:
            self.assertEqual(len(opening) % 2, 0, opening)
            self.assertGreaterEqual(len(opening), 2, opening)
            self.assertLess(len(opening), CELL_COUNT, opening)

    def test_every_opening_is_written_around_the_centre(self):
        for opening in BOOK:
            self.assertEqual(opening[0], (0, 0), opening)
        for size in (15, 20):
            self.assertEqual(place(size, BOOK[0])[0], centre(size))

    def test_no_opening_hands_either_side_a_four(self):
        # A four at the start of the game is a forced win, which would turn the
        # pair into two worthless games.  Two stones per side cannot make one.
        for size in (15, 20):
            for opening in BOOK:
                board = Board(size)
                stones = place(size, opening)
                for index, (x, y) in enumerate(stones):
                    board.place(x, y, BLACK if index % 2 == 0 else WHITE)
                self.assertFalse(board.wins(*stones[-1]), opening)
                counts = [board.cells.count(BLACK), board.cells.count(WHITE)]
                self.assertLessEqual(abs(counts[0] - counts[1]), 1, opening)

    def test_the_book_offers_several_distinct_positions(self):
        self.assertGreaterEqual(len(BOOK), 4)
        self.assertEqual(len(set(BOOK)), len(BOOK))

    def test_validate_refuses_a_broken_opening(self):
        with self.assertRaises(ValueError):
            validate(((7, 7),), 15)  # odd: white would move first
        with self.assertRaises(ValueError):
            validate(((7, 7), (7, 7)), 15)  # one point, twice
        with self.assertRaises(ValueError):
            validate(((7, 7), (SIZE, 0)), 15)  # off a 15x15 board
        with self.assertRaises(ValueError):
            validate(((7, 7), (-1, 0)), 15)  # off the board, other side


class PlanTests(unittest.TestCase):
    def test_pairs_share_an_opening(self):
        positions = plan(10, 15, random.Random(0))
        self.assertEqual(len(positions), 10)
        for index in range(0, 10, 2):
            self.assertEqual(positions[index], positions[index + 1])

    def test_odd_count_leaves_the_last_game_unpaired(self):
        positions = plan(5, 15, random.Random(0))
        self.assertEqual(len(positions), 5)
        self.assertEqual(positions[0], positions[1])
        self.assertEqual(positions[2], positions[3])

    def test_empty_plan(self):
        self.assertEqual(plan(0, 15), [])

    def test_draws_come_from_the_book_and_vary(self):
        positions = plan(200, 15, random.Random(1))
        book = {place(15, offsets) for offsets in BOOK}
        for opening in positions:
            self.assertIn(opening, book)
        self.assertGreater(len(set(positions)), 1)

    def test_openings_move_with_the_board(self):
        small = plan(2, 15, random.Random(4))[0]
        large = plan(2, 20, random.Random(4))[0]
        self.assertEqual(small[0], (7, 7))
        self.assertEqual(large[0], (9, 9))
        validate(large, 20)

    def test_same_seed_replays_the_same_draw(self):
        self.assertEqual(plan(6, 15, random.Random(7)), plan(6, 15, random.Random(7)))

    def test_one_series_uses_distinct_openings(self):
        # Drawing with replacement put the same position in three pairs of a
        # ten-game series often enough to defeat the point of drawing at all.
        for seed in range(20):
            positions = plan(len(BOOK) * 2, 15, random.Random(seed))
            pairs = [positions[index] for index in range(0, len(positions), 2)]
            self.assertEqual(len(set(pairs)), len(pairs), f"seed {seed}")

    def test_a_series_longer_than_the_book_still_fills(self):
        positions = plan(len(BOOK) * 2 + 4, 15, random.Random(3))
        self.assertEqual(len(positions), len(BOOK) * 2 + 4)
        for index in range(0, len(positions) - 1, 2):
            self.assertEqual(positions[index], positions[index + 1])


if __name__ == "__main__":
    unittest.main()
