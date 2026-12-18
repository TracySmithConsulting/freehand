"""A QR code, drawn by FreeHand itself (docs/other-devices.md).

For the sign-in link on the "Phones and other devices" page: the link
holds a one-time key, so it's never sent to a QR service on the internet,
and FreeHand needs no extra library for it.

Only what that needs: text as bytes, medium error correction, sizes 1 to
15 (up to 412 characters, far longer than a sign-in link). Follows the QR
standard (ISO/IEC 18004); tests/test_qr.py checks codes against ones read
back by an independent reader.

    matrix("https://...")   rows of True (dark) and False (light)
    svg("https://...")      the same as a picture, black on white
"""
from __future__ import annotations

from html import escape

MAX_VERSION = 15
# Medium error correction, by version (index 0 unused): correction bytes
# in each block, and how many blocks.
_ECC_PER_BLOCK = (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24)
_BLOCKS = (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10)
_QUIET = 4  # light squares around the code, which readers need


def _raw_codewords(version: int) -> int:
    """Bytes a code of this size holds, before error correction."""
    bits = (16 * version + 128) * version + 64
    if version >= 2:
        aligns = version // 7 + 2
        bits -= (25 * aligns - 10) * aligns - 55
        if version >= 7:
            bits -= 36
    return bits // 8


def _data_codewords(version: int) -> int:
    return _raw_codewords(version) - _ECC_PER_BLOCK[version] * _BLOCKS[version]


def capacity(version: int = MAX_VERSION) -> int:
    """The longest text, in bytes, a code of this size holds."""
    count_bits = 8 if version <= 9 else 16
    return (_data_codewords(version) * 8 - 4 - count_bits) // 8


# ── Error correction (Reed-Solomon over GF(256)) ─────────────────────

def _mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _mul(root, 2)
    return result


def _remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for i, coefficient in enumerate(divisor):
            result[i] ^= _mul(coefficient, factor)
    return result


# ── The bytes that go into the code ──────────────────────────────────

def _codewords(data: bytes, version: int) -> list[int]:
    """The text, padded, split into blocks, each with its correction
    bytes, and woven together as the standard asks."""
    bits: list[int] = []

    def put(value: int, length: int) -> None:
        bits.extend((value >> i) & 1 for i in range(length - 1, -1, -1))

    put(0b0100, 4)  # "bytes follow"
    put(len(data), 8 if version <= 9 else 16)
    for byte in data:
        put(byte, 8)
    room = _data_codewords(version) * 8
    put(0, min(4, room - len(bits)))
    put(0, -len(bits) % 8)
    pad = 0xEC
    while len(bits) < room:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    plain = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]

    blocks, ecc_len, raw = _BLOCKS[version], _ECC_PER_BLOCK[version], _raw_codewords(version)
    short_blocks = blocks - raw % blocks
    short_len = raw // blocks - ecc_len
    divisor = _divisor(ecc_len)
    data_blocks, ecc_blocks, at = [], [], 0
    for i in range(blocks):
        size = short_len + (0 if i < short_blocks else 1)
        block = plain[at:at + size]
        at += size
        data_blocks.append(block)
        ecc_blocks.append(_remainder(block, divisor))
    woven = [block[i] for i in range(short_len + 1) for block in data_blocks if i < len(block)]
    woven += [block[i] for i in range(ecc_len) for block in ecc_blocks]
    return woven


# ── Drawing ──────────────────────────────────────────────────────────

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


class _Grid:
    def __init__(self, version: int):
        self.version = version
        self.size = version * 4 + 17
        self.dark = [[False] * self.size for _ in range(self.size)]
        self.fixed = [[False] * self.size for _ in range(self.size)]  # not data

    def set(self, x: int, y: int, dark: bool) -> None:
        self.dark[y][x] = bool(dark)
        self.fixed[y][x] = True

    def draw_fixed_patterns(self) -> None:
        size = self.size
        for i in range(size):  # the dotted timing lines
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):  # the three corner squares
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < size and 0 <= y < size:
                        self.set(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        spots = self._alignment_spots()
        last = len(spots) - 1
        for i, cx in enumerate(spots):  # the small squares
            for j, cy in enumerate(spots):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue  # a corner square is there
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
        self.draw_format(0)  # keeps its squares out of the data; redrawn per mask
        self._draw_version()

    def _alignment_spots(self) -> list[int]:
        if self.version == 1:
            return []
        count = self.version // 7 + 2
        step = (self.version * 4 + count * 2 + 1) // (count * 2 - 2) * 2
        return [6] + sorted(self.size - 7 - i * step for i in range(count - 1))

    def draw_format(self, mask: int) -> None:
        """Which mask and correction level, written twice beside the corners."""
        data = mask  # medium correction is 00, then the mask's three bits
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = ((data << 10) | rem) ^ 0x5412

        def bit(i: int) -> bool:
            return (bits >> i) & 1 == 1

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

    def _draw_version(self) -> None:
        if self.version < 7:
            return
        rem = self.version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = (self.version << 12) | rem
        for i in range(18):
            a, b = self.size - 11 + i % 3, i // 3
            dark = (bits >> i) & 1 == 1
            self.set(a, b, dark)
            self.set(b, a, dark)

    def draw_data(self, codewords: list[int]) -> None:
        """Up and down in two-square columns, from the bottom right."""
        size, i, total = self.size, 0, len(codewords) * 8
        right = size - 1
        while right >= 1:
            if right == 6:
                right = 5  # the timing line's column is skipped
            for vert in range(size):
                for j in range(2):
                    x = right - j
                    upward = (right + 1) & 2 == 0
                    y = size - 1 - vert if upward else vert
                    if not self.fixed[y][x] and i < total:
                        self.dark[y][x] = (codewords[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2

    def flip(self, mask: int) -> None:
        """Apply a mask to the data squares (applying it again undoes it)."""
        hit = _MASKS[mask]
        for y in range(self.size):
            for x in range(self.size):
                if not self.fixed[y][x] and hit(x, y):
                    self.dark[y][x] = not self.dark[y][x]

    def penalty(self) -> int:
        """How hard this pattern is for a reader (the standard's four rules);
        the mask with the lowest score is used."""
        size, rows = self.size, self.dark
        columns = [[rows[y][x] for y in range(size)] for x in range(size)]
        score = 0
        for line in rows + columns:
            run, colour = 0, None
            for square in line:  # five or more of one colour in a row
                if square == colour:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run, colour = 1, square
            text = "".join("1" if s else "0" for s in line)
            for looks_like_corner in ("10111010000", "00001011101"):
                start = text.find(looks_like_corner)
                while start != -1:
                    score += 40
                    start = text.find(looks_like_corner, start + 1)
        for y in range(size - 1):  # two-by-two blocks of one colour
            for x in range(size - 1):
                if rows[y][x] == rows[y][x + 1] == rows[y + 1][x] == rows[y + 1][x + 1]:
                    score += 3
        dark = sum(map(sum, rows))  # far from half dark
        score += abs(dark * 20 - size * size * 10) // (size * size) * 10
        return score


def matrix(text: str) -> list[list[bool]]:
    """The code for this text: rows of squares, True for dark."""
    data = text.encode("utf-8")
    version = next((v for v in range(1, MAX_VERSION + 1) if len(data) <= capacity(v)), None)
    if version is None:
        raise ValueError(f"That's too long for a QR code here ({len(data)} bytes; the most is {capacity()}).")
    grid = _Grid(version)
    grid.draw_fixed_patterns()
    grid.draw_data(_codewords(data, version))
    best, best_score = 0, None
    for mask in range(8):
        grid.flip(mask)
        grid.draw_format(mask)
        score = grid.penalty()
        if best_score is None or score < best_score:
            best, best_score = mask, score
        grid.flip(mask)
    grid.flip(best)
    grid.draw_format(best)
    return grid.dark


def svg(text: str, label: str = "QR code") -> str:
    """The code as an SVG picture: black on white whatever the page's
    colours, because readers need the contrast. `label` is what a screen
    reader says for it."""
    rows = matrix(text)
    side = len(rows) + _QUIET * 2
    squares = "".join(f"M{x + _QUIET},{y + _QUIET}h1v1h-1z"
                      for y, row in enumerate(rows) for x, dark in enumerate(row) if dark)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {side} {side}" role="img" '
            f'aria-label="{escape(label, quote=True)}" shape-rendering="crispEdges">'
            f'<rect width="{side}" height="{side}" fill="#fff"/><path d="{squares}" fill="#000"/></svg>')
