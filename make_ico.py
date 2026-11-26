"""
Generates assets/remouse.ico from the Segoe MDL2 Assets glyph U+EDC6.
Run once before building the exe:
    python make_ico.py
"""
import os
from PIL import Image, ImageDraw, ImageFont

GLYPH    = "\uEDC6"
OUT_DIR  = "assets"
OUT_FILE = os.path.join(OUT_DIR, "remouse.ico")

font_path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "segmdl2.ttf")

os.makedirs(OUT_DIR, exist_ok=True)

# Draw at 256×256; PIL will downsample to all requested sizes when saving.
size = 256
img  = Image.new("RGBA", (size, size), (0, 0, 0, 0))
d    = ImageDraw.Draw(img)

font = ImageFont.truetype(font_path, int(size * 0.85))
fill = (230, 230, 230, 255)
bbox = d.textbbox((0, 0), GLYPH, font=font)
x    = (size - (bbox[2] - bbox[0])) // 2 - bbox[0]
y    = (size - (bbox[3] - bbox[1])) // 2 - bbox[1]

for ox, oy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
    d.text((x + ox, y + oy), GLYPH, font=font, fill=fill)
d.text((x, y), GLYPH, font=font, fill=fill)

ico_sizes = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]
img.save(OUT_FILE, format="ICO", sizes=ico_sizes)
print(f"Written {OUT_FILE}  (sizes: {', '.join(str(s[0]) for s in ico_sizes)})")
