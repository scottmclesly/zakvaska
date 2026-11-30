"""QR codes, worked out here rather than by a library.

The one thing a QR code is for in this app is getting a phone subscribed to
the notebook's ntfy topic in a single scan. That is a short address, so this
is the small end of the standard and nothing more: byte mode, error
correction level M, versions 1 to 10 (up to 213 bytes). Like the charts, the
coordinates are worked out in Python and a template emits the SVG — no
dependency, and no JS build step.

`matrix` is the whole of it: text in, a square of booleans out (True is a
dark module), or None when the text is too long for a version 10 symbol.
"""

from __future__ import annotations

from functools import cache

#: Level M. version -> (error-correction codewords per block,
#: ((how many blocks, data codewords in each), ...)).
_BLOCKS: dict[int, tuple[int, tuple[tuple[int, int], ...]]] = {
    1: (10, ((1, 16),)),
    2: (16, ((1, 28),)),
    3: (26, ((1, 44),)),
    4: (18, ((2, 32),)),
    5: (24, ((2, 43),)),
    6: (16, ((4, 27),)),
    7: (18, ((4, 31),)),
    8: (22, ((2, 38), (2, 39))),
    9: (22, ((3, 36), (2, 37))),
    10: (26, ((4, 43), (1, 44))),
}

#: Where the centres of the alignment patterns fall, on both axes.
_ALIGNMENT: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

MAX_VERSION = max(_BLOCKS)
#: The light margin a scanner needs around the symbol, in modules.
QUIET_ZONE = 4

Matrix = list[list[bool]]


# --- Reed-Solomon over GF(256) -----------------------------------------


@cache
def _field() -> tuple[tuple[int, ...], tuple[int, ...]]:
    exp = [0] * 512
    log = [0] * 256
    value = 1
    for power in range(255):
        exp[power] = value
        log[value] = power
        value <<= 1
        if value & 0x100:
            value ^= 0x11D
    for power in range(255, 512):
        exp[power] = exp[power - 255]
    return tuple(exp), tuple(log)


def _multiply(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    exp, log = _field()
    return exp[log[a] + log[b]]


@cache
def _generator(degree: int) -> tuple[int, ...]:
    """The divisor polynomial, highest power first, leading 1 left off."""
    exp, _ = _field()
    coefficients = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for index in range(degree):
            coefficients[index] = _multiply(coefficients[index], root)
            if index + 1 < degree:
                coefficients[index] ^= coefficients[index + 1]
        root = _multiply(root, 2)
    return tuple(coefficients)


def _error_correction(data: list[int], degree: int) -> list[int]:
    divisor = _generator(degree)
    remainder = [0] * degree
    for byte in data:
        factor = byte ^ remainder.pop(0)
        remainder.append(0)
        for index, coefficient in enumerate(divisor):
            remainder[index] ^= _multiply(coefficient, factor)
    return remainder


# --- From text to codewords --------------------------------------------


def _data_codewords(version: int) -> int:
    _, groups = _BLOCKS[version]
    return sum(count * size for count, size in groups)


def _count_bits(version: int) -> int:
    return 8 if version <= 9 else 16


def version_for(length: int) -> int | None:
    """The smallest symbol that holds `length` bytes, or None if none does."""
    for version in sorted(_BLOCKS):
        if 4 + _count_bits(version) + 8 * length <= 8 * _data_codewords(version):
            return version
    return None


def _codewords(payload: bytes, version: int) -> list[int]:
    """Data and error correction, interleaved in the order they are drawn."""
    capacity = 8 * _data_codewords(version)

    bits: list[int] = []

    def put(value: int, width: int) -> None:
        bits.extend((value >> shift) & 1 for shift in range(width - 1, -1, -1))

    put(0b0100, 4)  # byte mode
    put(len(payload), _count_bits(version))
    for byte in payload:
        put(byte, 8)
    put(0, min(4, capacity - len(bits)))  # terminator
    put(0, -len(bits) % 8)

    data = [
        int("".join(map(str, bits[start:start + 8])), 2)
        for start in range(0, len(bits), 8)
    ]
    padding = 0
    while len(data) < capacity // 8:
        data.append((0xEC, 0x11)[padding % 2])
        padding += 1

    ec_size, groups = _BLOCKS[version]
    blocks: list[list[int]] = []
    start = 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(data[start:start + size])
            start += size
    corrections = [_error_correction(block, ec_size) for block in blocks]

    out: list[int] = []
    for index in range(max(len(block) for block in blocks)):
        out.extend(block[index] for block in blocks if index < len(block))
    for index in range(ec_size):
        out.extend(block[index] for block in corrections)
    return out


# --- Drawing the symbol -------------------------------------------------


class _Symbol:
    def __init__(self, version: int) -> None:
        self.version = version
        self.size = 17 + 4 * version
        self.modules: Matrix = [[False] * self.size for _ in range(self.size)]
        self.fixed: Matrix = [[False] * self.size for _ in range(self.size)]

    def set(self, x: int, y: int, dark: bool) -> None:
        """A module that belongs to the pattern, not to the data."""
        if 0 <= x < self.size and 0 <= y < self.size:
            self.modules[y][x] = bool(dark)
            self.fixed[y][x] = True

    def draw_patterns(self) -> None:
        size = self.size
        for i in range(size):
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)

        for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    ring = max(abs(dx), abs(dy))
                    self.set(cx + dx, cy + dy, ring not in (2, 4))

        centres = _ALIGNMENT[self.version]
        last = len(centres) - 1
        for i, cy in enumerate(centres):
            for j, cx in enumerate(centres):
                # Three of the corners already hold a finder.
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

        self.draw_format(0)
        self.draw_version()

    def draw_format(self, mask: int) -> None:
        data = mask  # level M is 00 in the two bits above the mask
        remainder = data
        for _ in range(10):
            remainder = (remainder << 1) ^ ((remainder >> 9) * 0x537)
        bits = ((data << 10) | remainder) ^ 0x5412

        def bit(index: int) -> bool:
            return (bits >> index) & 1 == 1

        size = self.size
        for i in range(6):
            self.set(8, i, bit(i))
        self.set(8, 7, bit(6))
        self.set(8, 8, bit(7))
        self.set(7, 8, bit(8))
        for i in range(9, 15):
            self.set(14 - i, 8, bit(i))

        for i in range(8):
            self.set(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.set(8, size - 15 + i, bit(i))
        self.set(8, size - 8, True)

    def draw_version(self) -> None:
        if self.version < 7:
            return
        remainder = self.version
        for _ in range(12):
            remainder = (remainder << 1) ^ ((remainder >> 11) * 0x1F25)
        bits = (self.version << 12) | remainder
        for i in range(18):
            dark = (bits >> i) & 1 == 1
            a, b = self.size - 11 + i % 3, i // 3
            self.set(a, b, dark)
            self.set(b, a, dark)

    def draw_data(self, codewords: list[int]) -> None:
        size = self.size
        total = len(codewords) * 8
        index = 0
        for right in range(size - 1, 0, -2):
            if right <= 6:
                right -= 1  # the vertical timing line is skipped over
            upward = ((right + 1) & 2) == 0
            for step in range(size):
                y = size - 1 - step if upward else step
                for x in (right, right - 1):
                    if self.fixed[y][x] or index >= total:
                        continue
                    byte = codewords[index >> 3]
                    self.modules[y][x] = (byte >> (7 - (index & 7))) & 1 == 1
                    index += 1

    def masked(self, mask: int) -> Matrix:
        rule = _MASKS[mask]
        return [
            [
                dark != (not self.fixed[y][x] and rule(x, y))
                for x, dark in enumerate(row)
            ]
            for y, row in enumerate(self.modules)
        ]


_MASKS = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)

_FINDER_LIKE = (
    (True, False, True, True, True, False, True, False, False, False, False),
    (False, False, False, False, True, False, True, True, True, False, True),
)


def _penalty(grid: Matrix) -> int:
    """How hard this masking would be to read. Lower is better."""
    size = len(grid)
    columns = [[grid[y][x] for y in range(size)] for x in range(size)]
    score = 0

    for line in (*grid, *columns):
        run = 1
        for index in range(1, size + 1):
            if index < size and line[index] == line[index - 1]:
                run += 1
                continue
            if run >= 5:
                score += run - 2
            run = 1
        for start in range(size - 10):
            if tuple(line[start:start + 11]) in _FINDER_LIKE:
                score += 40

    for y in range(size - 1):
        for x in range(size - 1):
            if grid[y][x] == grid[y][x + 1] == grid[y + 1][x] == grid[y + 1][x + 1]:
                score += 3

    dark = sum(sum(row) for row in grid)
    score += 10 * (abs(dark * 20 - size * size * 10) // (size * size))
    return score


def matrix(text: str, *, mask: int | None = None) -> Matrix | None:
    """The symbol for `text`, or None when it is too long to draw.

    `mask` forces one of the eight maskings; left alone, the one that reads
    best is chosen, as the standard asks.
    """
    payload = text.encode("utf-8")
    version = version_for(len(payload))
    if version is None:
        return None

    symbol = _Symbol(version)
    symbol.draw_patterns()
    symbol.draw_data(_codewords(payload, version))

    def drawn(with_mask: int) -> Matrix:
        symbol.draw_format(with_mask)
        return symbol.masked(with_mask)

    if mask is not None:
        return drawn(mask)
    best = min(range(8), key=lambda candidate: _penalty(drawn(candidate)))
    return drawn(best)


# --- As a picture -------------------------------------------------------


def svg_path(grid: Matrix) -> tuple[str, int]:
    """One SVG path for every dark module, and the side of the view box.

    Runs of dark modules along a row become one rectangle each, which keeps
    the path a fraction of the size of a square per module.
    """
    parts: list[str] = []
    for y, row in enumerate(grid):
        x = 0
        while x < len(row):
            if not row[x]:
                x += 1
                continue
            start = x
            while x < len(row) and row[x]:
                x += 1
            parts.append(
                f"M{start + QUIET_ZONE} {y + QUIET_ZONE}h{x - start}v1h-{x - start}z"
            )
    return "".join(parts), len(grid) + 2 * QUIET_ZONE
