"""Draw FreeHand's app icons (freehand/static/icons/), for the home screen
on phones and the app list on computers (docs/other-devices.md).

The icon is "FH" in the page's own colours: cream letters on plum, with
the hand-drawn amber stroke from under the page's title. The letters are
plain shapes, not a font, so the icon is the same wherever it's drawn. It
fills the whole square and keeps everything in the middle, because phones
cut icons to their own shape (a circle, a rounded square).

The pictures are kept in the repository; run this only to change them:

    pip install pillow
    python scripts/make_app_icons.py
"""
from __future__ import annotations

import math
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "freehand" / "static" / "icons"
PLUM, CREAM, AMBER = "#7A3B69", "#FBF4E6", "#F6C978"
SIDE = 512
# The letters, as boxes on a 512 square: (left, top, right, bottom).
LETTERS = [
    (132, 150, 168, 330), (132, 150, 232, 186), (132, 222, 216, 258),   # F
    (272, 150, 308, 330), (344, 150, 380, 330), (272, 222, 380, 258),   # H
]
STROKE_WIDTH = 14


def stroke_points(steps: int = 64) -> list[tuple[float, float]]:
    """The wavy line under the letters."""
    return [(128 + 256 * i / steps, 366 + 7 * math.sin(i / steps * math.pi * 3.2)) for i in range(steps + 1)]


def svg() -> str:
    boxes = "".join(f'<rect x="{left}" y="{top}" width="{right - left}" height="{bottom - top}"/>'
                    for left, top, right, bottom in LETTERS)
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in stroke_points(32))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIDE} {SIDE}">'
            f'<title>FreeHand</title><rect width="{SIDE}" height="{SIDE}" fill="{PLUM}"/>'
            f'<g fill="{CREAM}">{boxes}</g>'
            f'<polyline points="{line}" fill="none" stroke="{AMBER}" stroke-width="{STROKE_WIDTH}" '
            f'stroke-linecap="round" stroke-linejoin="round"/></svg>\n')


def png(size: int):
    from PIL import Image, ImageDraw
    scale = 4  # drawn big, then shrunk, for smooth edges
    big = SIDE * scale
    image = Image.new("RGB", (big, big), PLUM)
    draw = ImageDraw.Draw(image)
    for left, top, right, bottom in LETTERS:
        draw.rectangle((left * scale, top * scale, right * scale - 1, bottom * scale - 1), fill=CREAM)
    points = [(x * scale, y * scale) for x, y in stroke_points()]
    draw.line(points, fill=AMBER, width=STROKE_WIDTH * scale, joint="curve")
    radius = STROKE_WIDTH * scale / 2
    for x, y in (points[0], points[-1]):  # round ends
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=AMBER)
    return image.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "icon.svg").write_text(svg(), encoding="utf-8", newline="\n")
    for name, size in (("icon-192.png", 192), ("icon-512.png", 512), ("apple-touch-icon.png", 180)):
        png(size).save(OUT / name, optimize=True)
        print("made", OUT / name)


if __name__ == "__main__":
    main()
