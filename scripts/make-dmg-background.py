"""The disk image's window background: background.png and background@2x.png.

Used by scripts/make-dmg.sh. 640 x 460 points, matching window_rect and the icon
positions in packaging/dmg_settings.py (Peek at x=170, Applications at x=470, y=170).
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 640, 460
ICON_Y = 170
FONTS = (("/System/Library/Fonts/SFNS.ttf", 0), ("/System/Library/Fonts/Helvetica.ttc", 0))
BOLD_FONTS = (("/System/Library/Fonts/SFNS.ttf", 0), ("/System/Library/Fonts/Helvetica.ttc", 1))


def font(size: int, bold: bool = False):
    for name, index in BOLD_FONTS if bold else FONTS:
        try:
            f = ImageFont.truetype(name, size, index=index)
            if bold and name.endswith("SFNS.ttf"):
                f.set_variation_by_name("Semibold")
            return f
        except (OSError, ValueError):
            continue
    return ImageFont.load_default()


def centred(d: ImageDraw.ImageDraw, y: float, text: str, f, fill, s: int) -> None:
    d.text(((W * s - d.textlength(text, font=f)) / 2, y * s), text, fill=fill, font=f)


def render(s: int) -> Image.Image:
    img = Image.new("RGB", (W * s, H * s), (246, 246, 248))
    d = ImageDraw.Draw(img)
    centred(d, 28, "Drag Peek to Applications", font(22 * s, bold=True), (30, 30, 34), s)
    grey = (150, 150, 158)
    y = ICON_Y * s
    d.line([(250 * s, y), (372 * s, y)], fill=grey, width=6 * s)
    d.polygon([(392 * s, y), (368 * s, y - 15 * s), (368 * s, y + 15 * s)], fill=grey)
    f = font(13 * s)
    lines = (
        "First open: macOS may block Peek because it is not from the App Store.",
        "Open System Settings > Privacy & Security and click Open Anyway.",
    )
    for i, line in enumerate(lines):
        centred(d, 270 + i * 20, line, f, (90, 90, 98), s)
    return img


def main(out: Path) -> None:
    render(1).save(out / "background.png")
    render(2).save(out / "background@2x.png")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
