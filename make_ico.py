"""
Generates remouse.ico from the Segoe MDL2 Assets glyph U+EDC6.
Run once before building the exe:
    python make_ico.py
"""
import os
from PIL import Image, ImageDraw, ImageFont

GLYPH     = "\uEDC6"
OUT_FILE  = "remouse.ico"
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]

font_path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "segmdl2.ttf")

frames = []
for size in ICO_SIZES:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d   = ImageDraw.Draw(img)

    font  = ImageFont.truetype(font_path, int(size * 0.85))
    fill  = (230, 230, 230, 255)
    bbox  = d.textbbox((0, 0), GLYPH, font=font)
    x = (size - (bbox[2] - bbox[0])) // 2 - bbox[0]
    y = (size - (bbox[3] - bbox[1])) // 2 - bbox[1]

    for ox, oy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
        d.text((x + ox, y + oy), GLYPH, font=font, fill=fill)
    d.text((x, y), GLYPH, font=font, fill=fill)

    frames.append(img)

frames[0].save(OUT_FILE, format="ICO", sizes=[(s, s) for s in ICO_SIZES],
               append_images=frames[1:])
print(f"Written {OUT_FILE}  ({', '.join(str(s) for s in ICO_SIZES)} px)")
