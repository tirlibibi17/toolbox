"""Draw the Toolbox icons: a toolbox on a rounded tile.

Original artwork. icons/toolbox.ico is the app's icon and shows in the tray;
icons/updates.ico has an orange dot and shows while updates are waiting.

Usage:  python tools/make_icon.py
Also writes docs/icon_preview.png. Needs Pillow.
"""
import os

from PIL import Image, ImageDraw

SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
TOP, BOTTOM, DARK = (74, 128, 226), (32, 62, 148), (20, 36, 92)
DOT = (255, 140, 26)


def draw(size, updates):
    s = 1024
    tile = Image.new("RGB", (1, s))
    for y in range(s):
        tile.putpixel((0, y), tuple(round(a + (b - a) * y / s) for a, b in zip(TOP, BOTTOM)))
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), radius=220, fill=255)
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    image.paste(tile.resize((s, s)), (0, 0), mask)
    d = ImageDraw.Draw(image)
    white = (255, 255, 255)
    d.rounded_rectangle((350, 215, 674, 480), radius=80, outline=white, width=72)   # handle
    d.rounded_rectangle((150, 350, 874, 800), radius=80, fill=white)                # box
    d.rectangle((150, 535, 874, 585), fill=DARK)                                    # lid
    d.rounded_rectangle((437, 490, 587, 640), radius=36, fill=DARK)                 # lock
    if size > 24:
        d.rounded_rectangle((477, 530, 547, 600), radius=18, fill=(255, 214, 90))
    if updates:
        d.ellipse((560, -10, 1034, 464), fill=(0, 0, 0, 0))
        d.ellipse((612, 40, 984, 412), fill=DOT)
    return image.resize((size, size), Image.LANCZOS)


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    preview = Image.new("RGBA", (620, 300), (255, 255, 255, 255))
    ImageDraw.Draw(preview).rectangle((0, 150, 620, 300), fill=(32, 32, 36, 255))
    for column, (name, updates) in enumerate((("toolbox", False), ("updates", True))):
        images = {size: draw(size, updates) for size in SIZES}
        images[256].save(os.path.join(root, "icons", f"{name}.ico"), sizes=[(s, s) for s in SIZES],
                         append_images=[images[s] for s in SIZES if s != 256])
        for middle in (75, 225):
            x = 20 + column * 310
            for size in (128, 48, 32, 16):
                preview.alpha_composite(images[size], (x, middle - size // 2))
                x += size + 14
    preview.save(os.path.join(root, "docs", "icon_preview.png"))


if __name__ == "__main__":
    main()
