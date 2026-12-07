import unittest

from arena.board import (
    BLACK,
    DOUBLE_FOUR,
    DOUBLE_THREE,
    OVERLINE,
    SIZE,
    WHITE,
    Board,
    IllegalMove,
)


class BoardTests(unittest.TestCase):
    def test_horizontal_five_wins(self):
        board = Board()
        for x in range(4):
            board.place(x, 3, BLACK)
        board.place(4, 3, BLACK)
        self.assertTrue(board.wins(4, 3))

    def test_overline_counts(self):
        board = Board()
        for x in range(6):
            board.place(x, 0, BLACK)
        self.assertTrue(board.wins(5, 0))

    def test_gap_is_not_a_win(self):
        board = Board()
        for x in (0, 1, 2, 4):
            board.place(x, 0, BLACK)
        board.place(3, 1, WHITE)
        board.place(5, 0, BLACK)
        self.assertFalse(board.wins(5, 0))

    def test_diagonal_wins(self):
        board = Board()
        for i in range(5):
            board.place(i, i, WHITE)
        self.assertTrue(board.wins(4, 4))

    def test_rejects_out_of_bounds(self):
        with self.assertRaises(IllegalMove):
            Board().place(SIZE, 0, BLACK)

    def test_rejects_occupied(self):
        board = Board()
        board.place(1, 1, BLACK)
        with self.assertRaises(IllegalMove):
            board.place(1, 1, WHITE)

    def test_a_bigger_board_is_a_bigger_board(self):
        board = Board(20)
        self.assertEqual(len(board.cells), 400)
        board.place(19, 19, BLACK)
        self.assertTrue(board.in_bounds(19, 19))
        self.assertFalse(board.in_bounds(20, 0))
        board.place(15, 0, WHITE)  # outside a 15x15 board, inside this one
        with self.assertRaises(IllegalMove):
            Board().place(15, 0, BLACK)


def placed(board: Board, colour: int, *stones) -> None:
    for x, y in stones:
        board.place(x, y, colour)


class RenjuTests(unittest.TestCase):
    def setUp(self):
        self.board = Board(15, renju=True)

    def test_exact_five_still_wins(self):
        placed(self.board, BLACK, (0, 3), (1, 3), (2, 3), (3, 3), (4, 3))
        self.assertTrue(self.board.wins(4, 3))
        self.assertIsNone(self.board.forbidden(4, 3))

    def test_overline_is_forbidden_for_black(self):
        placed(self.board, BLACK, (0, 3), (1, 3), (2, 3), (3, 3), (4, 3), (5, 3))
        self.assertFalse(self.board.wins(5, 3))
        self.assertEqual(self.board.forbidden(5, 3), OVERLINE)

    def test_overline_wins_for_white(self):
        placed(self.board, WHITE, (0, 3), (1, 3), (2, 3), (3, 3), (4, 3), (5, 3))
        self.assertTrue(self.board.wins(5, 3))
        self.assertIsNone(self.board.forbidden(5, 3))

    def test_a_five_beats_a_forbidden_shape_elsewhere(self):
        # A gap in a vertical six and a horizontal four: the stone at (4, 3)
        # completes five across, so it is a win even though the same stone makes
        # a seven down.  The referee asks ``wins`` before ``forbidden``.
        placed(self.board, BLACK, (0, 3), (1, 3), (2, 3), (3, 3))
        placed(self.board, BLACK, (4, 0), (4, 1), (4, 2), (4, 4), (4, 5), (4, 6))
        self.board.place(4, 3, BLACK)
        self.assertTrue(self.board.wins(4, 3))

    def test_double_four_is_forbidden(self):
        # Two open threes that a single stone turns into two open fours.
        placed(self.board, BLACK, (2, 5), (3, 5), (4, 5))
        placed(self.board, BLACK, (5, 2), (5, 3), (5, 4))
        self.board.place(5, 5, BLACK)
        self.assertEqual(self.board.forbidden(5, 5), DOUBLE_FOUR)

    def test_double_three_is_forbidden(self):
        placed(self.board, BLACK, (3, 5), (4, 5))
        placed(self.board, BLACK, (5, 3), (5, 4))
        self.board.place(5, 5, BLACK)
        self.assertEqual(self.board.forbidden(5, 5), DOUBLE_THREE)

    def test_a_three_that_cannot_open_up_is_not_counted(self):
        # The vertical line is a live three, the horizontal one is walled in by
        # white: one three only, so the move is legal.
        placed(self.board, BLACK, (3, 5), (4, 5))
        placed(self.board, WHITE, (6, 5))
        placed(self.board, BLACK, (5, 3), (5, 4))
        self.board.place(5, 5, BLACK)
        self.assertIsNone(self.board.forbidden(5, 5))

    def test_free_style_ignores_the_restrictions(self):
        board = Board(15, renju=False)
        placed(board, BLACK, (0, 3), (1, 3), (2, 3), (3, 3), (4, 3), (5, 3))
        self.assertTrue(board.wins(5, 3))
        self.assertIsNone(board.forbidden(5, 3))


if __name__ == "__main__":
    unittest.main()
