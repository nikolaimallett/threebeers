"""Generate the app icons (design.md §8): a flat, single-accent mark.

Three pint glasses on a solid amber background, drawn at 4x resolution and
downscaled so the edges stay crisp. The 512 icon doubles as the maskable
icon: the background is full-bleed and the mark sits inside the safe zone
(a centered circle of 80% of the icon size).

Run from the repo root:

    .venv/bin/python tools/make_icons.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "app" / "static" / "icons"

CANVAS = 512
SUPERSAMPLE = 4

BACKGROUND = "#92400e"  # deep amber; also the manifest's theme color
MARK = "#fffbeb"  # warm white

# Glass geometry in canvas units. The outermost corners sit well inside the
# maskable safe zone (a centered circle of radius 0.4 * CANVAS = 204.8).
GLASS_HEIGHT = 170
GLASS_TOP_WIDTH = 88
GLASS_BOTTOM_WIDTH = 60
GLASS_SPACING = 118  # center to center


def draw_glasses(scale: int) -> Image.Image:
    image = Image.new("RGB", (CANVAS * scale, CANVAS * scale), BACKGROUND)
    draw = ImageDraw.Draw(image)
    top = (CANVAS - GLASS_HEIGHT) / 2 * scale
    bottom = top + GLASS_HEIGHT * scale
    for offset in (-GLASS_SPACING, 0, GLASS_SPACING):
        center_x = (CANVAS / 2 + offset) * scale
        half_top = GLASS_TOP_WIDTH / 2 * scale
        half_bottom = GLASS_BOTTOM_WIDTH / 2 * scale
        draw.polygon(
            [
                (center_x - half_top, top),
                (center_x + half_top, top),
                (center_x + half_bottom, bottom),
                (center_x - half_bottom, bottom),
            ],
            fill=MARK,
        )
    return image


def render(size: int) -> Image.Image:
    return draw_glasses(SUPERSAMPLE).resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for size in (192, 512):
        path = OUT_DIR / f"icon-{size}.png"
        render(size).save(path)
        print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
