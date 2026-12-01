"""Structural checks for the desktop QR encoder, with no decoder dependency."""

import hashlib
import unittest
from unittest.mock import patch

from dikte import qr


_FORMAT_WORDS = {
    "L": (0x77C4, 0x72F3, 0x7DAA, 0x789D, 0x662F, 0x6318, 0x6C41, 0x6976),
    "M": (0x5412, 0x5125, 0x5E7C, 0x5B4B, 0x45F9, 0x40CE, 0x4F97, 0x4AA0),
}


def _lsb_first(modules):
    return sum(bit << i for i, bit in enumerate(modules))


def _format_copies(grid):
    size = len(grid)
    near = [grid[y][8] for y in (0, 1, 2, 3, 4, 5, 7, 8)]
    near.extend(grid[8][x] for x in (7, 5, 4, 3, 2, 1, 0))
    far = grid[8][-8:][::-1] + [row[8] for row in grid[-7:]]
    return _lsb_first(near), _lsb_first(far)


class Matrix(unittest.TestCase):
    def test_finders_separators_and_timing(self):
        grid = qr.matrix("desktop settings")
        size = 21
        self.assertEqual(len(grid), size)
        self.assertTrue(all(len(row) == size for row in grid))
        self.assertTrue(all(type(bit) is bool for row in grid for bit in row))
        finder = ("1111111", "1000001", "1011101", "1011101",
                  "1011101", "1000001", "1111111")
        for x, y in ((0, 0), (size - 7, 0), (0, size - 7)):
            with self.subTest(x=x, y=y):
                expected = [[bit == "1" for bit in row] for row in finder]
                self.assertEqual([row[x:x + 7] for row in grid[y:y + 7]], expected)
        self.assertEqual(grid[7][:8] + grid[7][-8:] + grid[-8][:8], [False] * 24)
        self.assertEqual(grid[6][8:13], [True, False, True, False, True])
        self.assertEqual([grid[y][6] for y in range(8, 13)], grid[6][8:13])
        self.assertTrue(grid[size - 8][8])

    def test_bch_format_words_and_lowest_penalty_mask(self):
        for level, words in _FORMAT_WORDS.items():
            with self.subTest(level=level):
                scored = []
                penalty = qr._penalty

                def record(grid):
                    near, far = _format_copies(grid)
                    self.assertEqual(near, far)
                    scored.append((penalty(grid), words.index(near)))
                    return scored[-1][0]

                with patch.object(qr, "_penalty", side_effect=record):
                    chosen = qr.matrix("dikte://import#zexample", level)
                self.assertEqual([mask for _, mask in scored], list(range(8)))
                near, far = _format_copies(chosen)
                self.assertEqual(near, far)
                self.assertEqual(words.index(near), min(scored)[1])

    def test_version_7_bch_words(self):
        grid = qr.matrix("a" * 135)
        size = 17 + 4 * 7
        self.assertEqual(len(grid), size)
        positions = [(y, x) for y in range(6) for x in range(size - 11, size - 8)]
        self.assertEqual(_lsb_first(grid[y][x] for y, x in positions), 0x07C94)
        self.assertEqual(_lsb_first(grid[x][y] for y, x in positions), 0x07C94)

    def test_version_32_alignment_pattern(self):
        grid = qr.matrix("a" * 1900)
        self.assertEqual(len(grid), 17 + 4 * 32)
        expected = ("11111", "10001", "10101", "10001", "11111")
        self.assertEqual([row[32:37] for row in grid[4:9]],
                         [[bit == "1" for bit in row] for row in expected])

    def test_selects_smallest_version(self):
        for length, level, version in ((17, "L", 1), (18, "L", 2), (230, "L", 9),
                                       (231, "L", 10), (14, "M", 1), (15, "M", 2)):
            with self.subTest(length=length, level=level):
                self.assertEqual(len(qr.matrix("a" * length, level)), 17 + 4 * version)

    def test_utf8_byte_capacity_includes_eci(self):
        self.assertEqual(len(qr.matrix("é" * 8)), 21)
        self.assertEqual(len(qr.matrix("é" * 8 + "a")), 25)

    def test_v40_capacity_boundary(self):
        for level, limit in (("L", 2953), ("M", 2331)):
            with self.subTest(level=level):
                self.assertEqual(len(qr.matrix("a" * limit, level)), 17 + 4 * 40)
                with self.assertRaises(ValueError):
                    qr.matrix("a" * (limit + 1), level)

    def test_rejects_unsupported_level(self):
        with self.assertRaises(ValueError):
            qr.matrix("example", "Q")


class ErrorCorrection(unittest.TestCase):
    def test_hello_world_reference_codewords(self):
        # Version 1-M alphanumeric example from Thonky's QR error correction tutorial.
        data = bytes((32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17))
        expected = bytes((196, 35, 39, 119, 235, 215, 231, 226, 93, 23))
        self.assertEqual(qr._rs_remainder(data, qr._rs_generator(10)), expected)


class Penalty(unittest.TestCase):
    def test_uniform_grid_penalty(self):
        self.assertEqual(qr._penalty([[False] * 5 for _ in range(5)]), 178)

    def test_finder_like_ratio_penalty(self):
        line = [bit == "1" for bit in "000010111010000"]
        self.assertEqual(qr._line_penalty(line), 80)
        scaled = [bit for bit in line for _ in range(2)]
        self.assertEqual(qr._line_penalty(scaled), 96)


class Golden(unittest.TestCase):
    """Whole grids pinned by hash. Each was identical, module for module, to
    libqrencode's (`qrencode -8 -m 0 -t ASCII`) when it was recorded, so a
    change in placement, masking or the tables shows up here."""

    CASES = (
        ("dikte://import#z" + "Ab0_-" * 120, "L", 85,
         "33bfed8ac5f474445944e6150396639d133d0a93acfdce1740060ba0b5a92699"),
        ("dikte://import#z" + "Qx9" * 300, "M", 117,
         "8971ed37c5e165323cc2d2bf9eda24c526da9001dc5a39790c6b8c8c76bd2f8e"),
    )

    def test_grids_match_the_recorded_reference(self):
        for text, level, size, digest in self.CASES:
            grid = qr.matrix(text, level)
            bits = "".join("1" if dark else "0" for row in grid for dark in row)
            self.assertEqual(len(grid), size)
            self.assertEqual(hashlib.sha256(bits.encode()).hexdigest(), digest)
