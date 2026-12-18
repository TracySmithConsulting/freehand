"""FreeHand draws its own QR codes (core/qr.py), for the sign-in link on
the "Phones and other devices" page. A code a phone can't read strands
someone at the sign-in screen, so these read every code back.

The reader below is written separately from the drawing code, from the QR
standard's own tables (where the fixed patterns go, how the bytes are
split into blocks, the error-correction arithmetic), so the two can't
share a mistake. The codes were also read by an outside reader (zxing)
when this was written; the fingerprints at the end pin those exact codes.
"""
import hashlib
import re

import pytest

from core import qr

# From the standard, for medium error correction, sizes 1 to 15.
BYTES_THAT_FIT = [14, 26, 42, 62, 84, 106, 122, 152, 180, 213, 251, 287, 331, 362, 412]
SMALL_SQUARES_AT = [[], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46],
                    [6, 28, 50], [6, 30, 54], [6, 32, 58], [6, 34, 62], [6, 26, 46, 66], [6, 26, 48, 70]]
# Correction bytes in each block, then (how many blocks, text bytes in each).
BLOCKS = [(10, [(1, 16)]), (16, [(1, 28)]), (26, [(1, 44)]), (18, [(2, 32)]), (24, [(2, 43)]), (16, [(4, 27)]),
          (18, [(4, 31)]), (22, [(2, 38), (2, 39)]), (22, [(3, 36), (2, 37)]), (26, [(4, 43), (1, 44)]),
          (30, [(1, 50), (4, 51)]), (22, [(6, 36), (2, 37)]), (22, [(8, 37), (1, 38)]), (24, [(4, 40), (5, 41)]),
          (24, [(5, 41), (5, 42)])]
MASKS = [
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
]

# Powers of two in the code's arithmetic (GF(256), polynomial 0x11D).
POWER = [1] * 255
for _i in range(1, 255):
    POWER[_i] = POWER[_i - 1] * 2 ^ (0x11D if POWER[_i - 1] & 0x80 else 0)
LOG = {value: i for i, value in enumerate(POWER)}


def times(a, b):
    return 0 if 0 in (a, b) else POWER[(LOG[a] + LOG[b]) % 255]


def fixed_squares(size, version):
    """Which squares hold the patterns every code has, not the text."""
    fixed = [[False] * size for _ in range(size)]

    def mark(rows, columns):
        for r in rows:
            for c in columns:
                fixed[r][c] = True

    mark(range(9), range(9))                    # top-left corner square and the format beside it
    mark(range(9), range(size - 8, size))       # top right
    mark(range(size - 8, size), range(9))       # bottom left
    mark([6], range(size))                      # the dotted lines
    mark(range(size), [6])
    spots = SMALL_SQUARES_AT[version - 1]
    for r in spots:
        for c in spots:
            if (r, c) in ((6, 6), (6, spots[-1]), (spots[-1], 6)):
                continue
            mark(range(r - 2, r + 3), range(c - 2, c + 3))
    if version >= 7:
        mark(range(6), range(size - 11, size - 8))
        mark(range(size - 11, size - 8), range(6))
    return fixed


def read(code):
    """The text in a code, as bytes. Fails if anything in it is off."""
    size = len(code)
    assert all(len(row) == size for row in code) and (size - 17) % 4 == 0
    version = (size - 17) // 4

    # Which mask: 15 bits beside the top-left corner, and again at the other two.
    first = [(r, 8) for r in (0, 1, 2, 3, 4, 5, 7, 8)] + [(8, c) for c in (7, 5, 4, 3, 2, 1, 0)]
    second = [(8, size - 1 - i) for i in range(8)] + [(size - 7 + i, 8) for i in range(7)]
    words = []
    for places in (first, second):
        word = sum(1 << i for i, (r, c) in enumerate(places) if code[r][c]) ^ 0x5412
        check = word
        for bit in range(14, 9, -1):
            if check >> bit & 1:
                check ^= 0x537 << (bit - 10)
        assert check == 0, "the format bits don't add up"
        words.append(word)
    assert words[0] == words[1]
    assert words[0] >> 13 == 0, "not medium error correction"
    mask = MASKS[words[0] >> 10 & 7]
    assert code[size - 8][8], "the always-dark square is light"

    fixed = fixed_squares(size, version)
    bits, column, upward = [], size - 1, True
    while column > 0:
        if column == 6:
            column -= 1
        for row in (range(size - 1, -1, -1) if upward else range(size)):
            for c in (column, column - 1):
                if not fixed[row][c]:
                    bits.append(code[row][c] != mask(row, c))
        column, upward = column - 2, not upward
    stream = [sum(bit << (7 - i) for i, bit in enumerate(bits[at:at + 8])) for at in range(0, len(bits) - 7, 8)]

    correction, groups = BLOCKS[version - 1]
    sizes = [length for count, length in groups for _ in range(count)]
    assert len(stream) == sum(sizes) + correction * len(sizes), "the wrong number of bytes for this size"
    blocks, at = [[] for _ in sizes], 0
    for i in range(max(sizes)):
        for block, length in zip(blocks, sizes):
            if i < length:
                block.append(stream[at])
                at += 1
    for i in range(correction):
        for block in blocks:
            block.append(stream[at])
            at += 1
    for block in blocks:  # every block must pass its own error check
        for root in range(correction):
            total = 0
            for byte in block:
                total = times(total, POWER[root]) ^ byte
            assert total == 0, "a block fails its error check"

    data = [byte for block, length in zip(blocks, sizes) for byte in block[:length]]
    text_bits = "".join(f"{byte:08b}" for byte in data)
    assert text_bits[:4] == "0100", "not marked as bytes"
    count_bits = 8 if version <= 9 else 16
    count = int(text_bits[4:4 + count_bits], 2)
    start = 4 + count_bits
    return bytes(int(text_bits[start + 8 * i:start + 8 * i + 8], 2) for i in range(count))


def fingerprint(text):
    code = qr.matrix(text)
    flat = "".join("1" if square else "0" for row in code for square in row)
    return len(code), hashlib.sha256(flat.encode()).hexdigest()[:16]


# ── Every code reads back as what went in ────────────────────────────

@pytest.mark.parametrize("text", [
    "FreeHand",
    "https://my-computer.example.ts.net/#sign-in=AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_abcdefg",
    "http://192.168.1.20:8000/#sign-in=" + "x" * 43,
    "Thandi's phone: \u00e9\u00e8 \u4f60\u597d",
    "",
])
def test_a_code_reads_back_as_the_text_that_went_in(text):
    assert read(qr.matrix(text)).decode("utf-8") == text


@pytest.mark.parametrize("version", range(1, 16))
def test_every_size_reads_back_full_and_takes_what_the_standard_says(version):
    most = BYTES_THAT_FIT[version - 1]
    assert qr.capacity(version) == most
    text = "".join(chr(33 + (i * 7 + version) % 90) for i in range(most))
    code = qr.matrix(text)
    assert len(code) == version * 4 + 17  # as small as holds it
    assert read(code).decode("ascii") == text


def test_one_byte_more_goes_to_the_next_size_up():
    for version in range(1, 15):
        code = qr.matrix("a" * (BYTES_THAT_FIT[version - 1] + 1))
        assert len(code) == (version + 1) * 4 + 17
        assert read(code) == b"a" * (BYTES_THAT_FIT[version - 1] + 1)


def test_the_reader_here_notices_a_single_wrong_square():
    """So the tests above mean something: one text square the wrong way
    round, anywhere, and the reader refuses the code."""
    code = qr.matrix("https://example.ts.net/#sign-in=abc")
    size = len(code)
    fixed = fixed_squares(size, (size - 17) // 4)
    spots = [(r, c) for r in range(size) for c in range(size) if not fixed[r][c]]
    for r, c in spots[::37]:
        code[r][c] = not code[r][c]
        with pytest.raises(AssertionError):
            read(code)
        code[r][c] = not code[r][c]
    assert read(code) == b"https://example.ts.net/#sign-in=abc"


def test_a_real_sign_in_link_fits_with_room_to_spare():
    from core import other_devices, people, sessions
    token = sessions.make_link(people.OWNER_ID, minutes=15)["link"]
    longest = "https://" + "a" * 63 + ".tail-scale-name.ts.net:8000" + token
    assert len(longest) < qr.capacity() // 2
    assert read(qr.matrix(longest)).decode() == longest
    assert other_devices.LINK_MINUTES == 15


def test_text_too_long_for_a_code_is_refused_in_plain_words():
    with pytest.raises(ValueError, match="too long for a QR code"):
        qr.matrix("a" * 413)


# ── The parts a phone's camera looks for ─────────────────────────────

def test_the_three_corner_squares_and_dotted_lines_are_there():
    code = qr.matrix("https://example.ts.net/#sign-in=abc")
    size = len(code)
    corner = ["1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111"]
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        seen = ["".join("1" if code[top + r][left + c] else "0" for c in range(7)) for r in range(7)]
        assert seen == corner
    for i in range(8, size - 8):
        assert code[6][i] == (i % 2 == 0) and code[i][6] == (i % 2 == 0)


def test_the_picture_is_black_on_white_with_a_light_border_and_a_name():
    code = qr.matrix("FreeHand")
    picture = qr.svg("FreeHand", 'The "sign-in" code <here>')
    side = len(code) + 8  # four light squares on every side, which readers need
    assert f'viewBox="0 0 {side} {side}"' in picture
    assert f'<rect width="{side}" height="{side}" fill="#fff"/>' in picture and 'fill="#000"' in picture
    assert 'role="img"' in picture
    assert 'aria-label="The &quot;sign-in&quot; code &lt;here&gt;"' in picture
    drawn = re.findall(r"M(\d+),(\d+)h1v1h-1z", picture)
    assert len(drawn) == sum(map(sum, code))
    assert all(4 <= int(x) < side - 4 and 4 <= int(y) < side - 4 for x, y in drawn)
    assert "<script" not in picture and "href" not in picture


# ── Exactly the codes an outside reader read ─────────────────────────

@pytest.mark.parametrize("text, size, print_", [
    ("FreeHand", 21, "1bde206e72cbb5c0"),
    ("https://my-computer.example.ts.net/#sign-in=AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_abcdefg", 41, "616173015e95d67e"),
    ("http://192.168.1.20:8000/#sign-in=" + "x" * 43, 37, "18a81bd642fac9f4"),
    ("Thandi's phone: \u00e9\u00e8 \u4f60\u597d", 29, "dcc4ff6679ab6698"),
    ("a" * 412, 77, "9ba4dbe6cde1bec0"),
])
def test_codes_stay_exactly_as_an_outside_reader_read_them(text, size, print_):
    assert fingerprint(text) == (size, print_)
