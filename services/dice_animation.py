"""A short animated GIF of a die tumbling and landing on the roll's result, for roll messages.

The die's shape follows the die rolled (d4 triangle, d6 square, d8 diamond, d10/d12 pentagon,
d20 hexagon outline, anything else a circle). A natural 20 lands gold, a natural 1 red.
"""
import io
import math
import random

from PIL import Image, ImageDraw, ImageFont

SIZE = 160
FRAMES = 16
SIDES_SHAPE = {4: 3, 6: 4, 8: 4, 10: 5, 12: 5, 20: 6}

PALETTE = {
    'normal': ((88, 101, 242), (235, 238, 255)),   # die face, number
    'crit': ((240, 178, 50), (60, 35, 0)),
    'fumble': ((200, 50, 60), (255, 235, 235)),
}


def _font(size):
    for name in ('arialbd.ttf', 'DejaVuSans-Bold.ttf', 'arial.ttf'):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _polygon(cx, cy, radius, corners, angle, sides):
    if sides == 6:  # square sitting flat (a d8 stays a diamond, on its corner)
        angle += math.pi / 4
    elif corners in (3, 5, 6):  # point up
        angle -= math.pi / 2
    return [(cx + radius * math.cos(angle + 2 * math.pi * i / corners),
             cy + radius * math.sin(angle + 2 * math.pi * i / corners)) for i in range(corners)]


def _frame(sides, number, angle, scale, colors, label):
    face, ink = colors
    image = Image.new('RGBA', (SIZE, SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    cx = cy = SIZE / 2
    radius = SIZE * 0.42 * scale
    corners = SIDES_SHAPE.get(sides)
    shadow = tuple(max(0, c - 70) for c in face)
    if corners:
        draw.polygon(_polygon(cx + 4, cy + 5, radius, corners, angle, sides), fill=shadow)
        points = _polygon(cx, cy, radius, corners, angle, sides)
        draw.polygon(points, fill=face, outline=(255, 255, 255), width=3)
        if sides == 20:  # icosahedron facets: a centre triangle joined to the hexagon's corners
            inner = _polygon(cx, cy, radius * 0.58, 3, angle, 20)
            facet = tuple(min(255, c + 45) for c in face)
            draw.polygon(inner, fill=facet, outline=(255, 255, 255), width=2)
            for k, p in enumerate(inner):
                for j in (2 * k - 1, 2 * k, 2 * k + 1):
                    draw.line([p, points[j % 6]], fill=(255, 255, 255), width=2)
    else:
        draw.ellipse([cx - radius + 4, cy - radius + 5, cx + radius + 4, cy + radius + 5], fill=shadow)
        draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=face, outline=(255, 255, 255), width=3)
    text = str(number)
    font = _font(int(SIZE * (0.30 if len(text) <= 2 else 0.22) * scale))
    box = draw.textbbox((0, 0), text, font=font)
    draw.text((cx - (box[2] - box[0]) / 2 - box[0], cy - (box[3] - box[1]) / 2 - box[1]), text, font=font,
              fill=ink, stroke_width=2, stroke_fill=shadow)
    if label:
        small = _font(16)
        box = draw.textbbox((0, 0), label, font=small)
        draw.text((SIZE - (box[2] - box[0]) - 6, SIZE - (box[3] - box[1]) - 8), label, font=small,
                  fill=(255, 255, 255), stroke_width=2, stroke_fill=(30, 30, 40))
    return image


def roll_gif(sides, result, natural=None):
    """GIF bytes: the die tumbles through random faces and lands on `result`."""
    sides = int(sides) if sides else 6
    mood = 'normal'
    if sides == 20 and natural == 20:
        mood = 'crit'
    elif sides == 20 and natural == 1:
        mood = 'fumble'
    rng = random.Random()
    frames, durations = [], []
    for i in range(FRAMES):
        t = i / (FRAMES - 1)
        spin = (1 - t) ** 2 * 7 * math.pi            # fast spin that slows down
        bounce = 0.78 + 0.22 * abs(math.cos(t * 3.5 * math.pi)) * (1 - t) + 0.22 * t
        face = rng.randint(1, max(2, sides))
        frames.append(_frame(sides, face, spin, bounce, PALETTE['normal'], None))
        durations.append(int(40 + 90 * t * t))       # frames get slower as it lands
    final = _frame(sides, result, 0, 1.0, PALETTE[mood], f'd{sides}')
    frames.append(final)
    durations.append(60000)                           # then it rests on the result
    # GIF has no partial transparency: put the frames on Discord's dark background.
    flat = []
    for f in frames:
        bg = Image.new('RGB', (SIZE, SIZE), (43, 45, 49))
        bg.paste(f, mask=f)
        flat.append(bg.convert('P', palette=Image.ADAPTIVE, colors=64))
    out = io.BytesIO()
    flat[0].save(out, format='GIF', save_all=True, append_images=flat[1:], duration=durations, loop=1,
                 disposal=2, optimize=False)
    return out.getvalue()
