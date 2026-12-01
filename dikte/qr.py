"""Encode QR Code Model 2 grids in pure Python for the desktop settings window."""

from itertools import groupby, zip_longest


# ISO/IEC 18004 block tables, indexed by version minus one.
_ECC_WORDS = {
    "L": (
        7, 10, 15, 20, 26, 18, 20, 24, 30, 18,
        20, 24, 26, 30, 22, 24, 28, 30, 28, 28,
        28, 28, 30, 30, 26, 28, 30, 30, 30, 30,
        30, 30, 30, 30, 30, 30, 30, 30, 30, 30,
    ),
    "M": (
        10, 16, 26, 18, 24, 16, 18, 22, 22, 26,
        30, 22, 22, 24, 24, 28, 28, 26, 26, 26,
        26, 28, 28, 28, 28, 28, 28, 28, 28, 28,
        28, 28, 28, 28, 28, 28, 28, 28, 28, 28,
    ),
}
_BLOCK_COUNT = {
    "L": (
        1, 1, 1, 1, 1, 2, 2, 2, 2, 4,
        4, 4, 4, 4, 6, 6, 6, 6, 7, 8,
        8, 9, 9, 10, 12, 12, 12, 13, 14, 15,
        16, 17, 18, 19, 19, 20, 21, 22, 24, 25,
    ),
    "M": (
        1, 1, 1, 2, 2, 4, 4, 4, 5, 5,
        5, 8, 9, 9, 10, 10, 11, 13, 14, 16,
        17, 17, 18, 20, 21, 23, 25, 26, 28, 29,
        31, 33, 35, 37, 38, 40, 43, 45, 47, 49,
    ),
}
_FORMAT_LEVEL = {"L": 1, "M": 0}

# Mask predicates return zero at the modules to invert. Coordinates are x, y.
_MASKS = (
    lambda x, y: (x + y) % 2,
    lambda x, y: y % 2,
    lambda x, y: x % 3,
    lambda x, y: (x + y) % 3,
    lambda x, y: (y // 2 + x // 3) % 2,
    lambda x, y: x * y % 2 + x * y % 3,
    lambda x, y: (x * y % 2 + x * y % 3) % 2,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2,
)


def _gf_tables():
    exp, log = [], [0] * 256
    value = 1
    for power in range(255):
        exp.append(value)
        log[value] = power
        value <<= 1
        if value & 256:
            value ^= 0x11D
    return exp * 2, log


_EXP, _LOG = _gf_tables()


def _gf_multiply(a, b):
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _rs_generator(degree):
    # Multiply by (x + alpha**i) for each consecutive root, starting at 1.
    polynomial = [1]
    for root in _EXP[:degree]:
        polynomial.append(0)
        for i in range(len(polynomial) - 1, 0, -1):
            polynomial[i] ^= _gf_multiply(polynomial[i - 1], root)
    return polynomial


def _rs_remainder(data, generator):
    degree = len(generator) - 1
    remainder = bytearray(data) + bytearray(degree)
    for i in range(len(data)):
        factor = remainder[i]
        if factor:
            for j in range(1, degree + 1):
                remainder[i + j] ^= _gf_multiply(generator[j], factor)
    return remainder[-degree:]


def _total_words(version):
    # Count modules left after reserving the function patterns and metadata.
    modules = (16 * version + 128) * version + 64
    if version >= 2:
        centers = version // 7 + 2
        modules -= (25 * centers - 10) * centers - 55
    if version >= 7:
        modules -= 36
    return modules // 8


def _data_words(data, eci, count_bits, capacity):
    bits = []

    def append(value, width):
        bits.extend((value >> i) & 1 for i in range(width - 1, -1, -1))

    if eci:
        append(0b0111, 4)  # ECI assignment 26 identifies UTF-8.
        append(26, 8)
    append(0b0100, 4)  # Byte mode.
    append(len(data), count_bits)
    for byte in data:
        append(byte, 8)
    bits.extend([0] * min(4, capacity * 8 - len(bits)))
    bits.extend([0] * (-len(bits) % 8))
    words = bytearray()
    for i in range(0, len(bits), 8):
        word = 0
        for bit in bits[i:i + 8]:
            word = (word << 1) | bit
        words.append(word)
    words.extend((0xEC, 0x11)[i % 2] for i in range(capacity - len(words)))
    return words


def _interleave(data, block_count, ecc_words):
    short_size, long_count = divmod(len(data), block_count)
    blocks, parity = [], []
    generator = _rs_generator(ecc_words)
    offset = 0
    for i in range(block_count):
        # Longer blocks are one codeword larger and follow the short blocks.
        size = short_size + (i >= block_count - long_count)
        block = data[offset:offset + size]
        blocks.append(block)
        parity.append(_rs_remainder(block, generator))
        offset += size
    words = bytearray(word for column in zip_longest(*blocks)
                      for word in column if word is not None)
    words.extend(word for column in zip(*parity) for word in column)
    return words


def _bch(value, polynomial):
    width = polynomial.bit_length() - 1
    remainder = value << width
    while remainder.bit_length() > width:
        remainder ^= polynomial << (remainder.bit_length() - width - 1)
    return (value << width) | remainder


def _draw_format(grid, level, mask):
    bits = _bch((_FORMAT_LEVEL[level] << 3) | mask, 0x537) ^ 0x5412
    size = len(grid)
    # Least significant bit first, skipping the timing row and column.
    near = ([(8, y) for y in (0, 1, 2, 3, 4, 5, 7, 8)]
            + [(x, 8) for x in (7, 5, 4, 3, 2, 1, 0)])
    far = ([(size - 1 - i, 8) for i in range(8)]
           + [(8, y) for y in range(size - 7, size)])
    for positions in (near, far):
        for i, (x, y) in enumerate(positions):
            grid[y][x] = bool(bits & (1 << i))
    grid[size - 8][8] = True


def _function_patterns(version, level):
    size = 17 + 4 * version
    grid = [[None] * size for _ in range(size)]
    for i in range(size):
        grid[6][i] = grid[i][6] = i % 2 == 0

    def square(cx, cy, radius, light_rings):
        for y in range(max(0, cy - radius), min(size, cy + radius + 1)):
            for x in range(max(0, cx - radius), min(size, cx + radius + 1)):
                grid[y][x] = max(abs(x - cx), abs(y - cy)) not in light_rings

    for x, y in ((3, 3), (size - 4, 3), (3, size - 4)):
        square(x, y, 4, (2, 4))
    if version >= 2:
        count = version // 7 + 2
        # Version 32 has a special step in the alignment pattern table.
        step = 26 if version == 32 else (size + 2 * count - 16) // (2 * count - 2) * 2
        centers = [6] + [size - 7 - i * step for i in range(count - 2, -1, -1)]
        corners = {(6, 6), (6, size - 7), (size - 7, 6)}
        for y in centers:
            for x in centers:
                if (x, y) not in corners:
                    square(x, y, 2, (1,))
    _draw_format(grid, level, 0)  # Reserve both copies before placing data.
    if version >= 7:
        bits = _bch(version, 0x1F25)
        for i in range(18):
            x, y = size - 11 + i % 3, i // 3
            grid[y][x] = grid[x][y] = bool(bits & (1 << i))
    return grid


def _place_data(grid, words):
    size = len(grid)
    bits = ((word >> i) & 1 for word in words for i in range(7, -1, -1))
    positions = []
    upwards = True
    for right in range(size - 1, 0, -2):
        # Skip the vertical timing column when crossing into the left half.
        column = right - (right <= 6)
        rows = range(size - 1, -1, -1) if upwards else range(size)
        for y in rows:
            for x in (column, column - 1):
                if grid[y][x] is None:
                    grid[y][x] = bool(next(bits, 0))  # Remainder modules are zero.
                    positions.append((x, y))
        upwards = not upwards
    return positions


def _line_penalty(line):
    runs = [len(list(run)) for _, run in groupby(line)]
    # Every run of at least five adds three, then one per extra module.
    penalty = sum(length - 2 for length in runs if length >= 5)

    # Include the light border for the finder-like ratio, but not as a run above.
    border = len(line)
    if line[0]:
        runs.insert(0, border)
    else:
        runs[0] += border
    if line[-1]:
        runs.append(border)
    else:
        runs[-1] += border
    for i in range(1, len(runs) - 5, 2):
        a, b, c, d, e = runs[i:i + 5]
        if a == b == d == e and c == 3 * a:
            before, after = runs[i - 1], runs[i + 5]
            penalty += 40 * ((before >= 4 * a and after >= a)
                             + (after >= 4 * a and before >= a))
    return penalty


def _penalty(grid):
    score = sum(map(_line_penalty, grid)) + sum(map(_line_penalty, zip(*grid)))
    for top, bottom in zip(grid, grid[1:]):
        score += 3 * sum(a == b == c == d for a, b, c, d in
                         zip(top, top[1:], bottom, bottom[1:]))
    area = len(grid) ** 2
    dark = sum(map(sum, grid))
    # Ten points for each full five percentage points away from half dark.
    return score + 10 * (abs(dark * 20 - area * 10) // area)


def matrix(text: str, level: str = "L") -> list[list[bool]]:
    """Return the smallest QR grid for UTF-8 text, with True for dark modules.

    The caller adds a four-module quiet zone when drawing the grid. Raise
    ValueError for an unsupported correction level or text that exceeds capacity.
    """
    if level not in _FORMAT_LEVEL:
        raise ValueError("QR correction level must be L or M")
    if len(text) > 2953:
        raise ValueError("Text is too long for a QR code")
    data = text.encode("utf-8")
    eci = not data.isascii()
    for version in range(1, 41):
        block_count = _BLOCK_COUNT[level][version - 1]
        ecc_words = _ECC_WORDS[level][version - 1]
        capacity = _total_words(version) - block_count * ecc_words
        count_bits = 8 if version <= 9 else 16
        if len(data) * 8 + count_bits + 4 + 12 * eci <= capacity * 8:
            break
    else:
        raise ValueError("Text is too long for a QR code")
    words = _interleave(_data_words(data, eci, count_bits, capacity), block_count, ecc_words)
    grid = _function_patterns(version, level)
    positions = _place_data(grid, words)
    best_score = float("inf")
    for mask, mask_at in enumerate(_MASKS):
        candidate = [row[:] for row in grid]
        for x, y in positions:
            if mask_at(x, y) == 0:
                candidate[y][x] = not candidate[y][x]
        _draw_format(candidate, level, mask)
        score = _penalty(candidate)
        if score < best_score:
            best_score, best = score, candidate
    return best
