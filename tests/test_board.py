import unittest

from arena.board import BLACK, SIZE, WHITE, Board, IllegalMove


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


if __name__ == "__main__":
    unittest.main()
