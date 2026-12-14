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


WIDE, TALL = 480, 210
DIE = 150          # each die is drawn at this size, then scaled to fit
BACKGROUND = (43, 45, 49)


def _die_image(sides, number, angle, colors, dim=False):
    """One die as an RGBA tile, reusing the single-die drawing."""
    global SIZE
    old, SIZE = SIZE, DIE
    try:
        tile = _frame(sides, number, angle, 1.0, colors, None)
    finally:
        SIZE = old
    if dim:  # a die that advantage/disadvantage dropped
        alpha = tile.getchannel('A').point(lambda a: a * 45 // 100)
        tile.putalpha(alpha)
    return tile


def roll_banner(sides, dice, total, natural=None):
    """A wide GIF: every die rolled (up to 6) tumbles in from the left, bounces across the
    message and lands on its own number; the total appears at the right.
    dice: [(value, kept)] in roll order. Returns GIF bytes."""
    sides = int(sides) if sides else 6
    rolled = len(list(dice)) or 1
    dice = list(dice)[:6] or [(total, True)]
    count = len(dice)
    mood = 'normal'
    if sides == 20 and natural == 20:
        mood = 'crit'
    elif sides == 20 and natural == 1:
        mood = 'fumble'
    total_area = 130
    lane = WIDE - total_area - 20
    cols = count if count <= 3 else 3               # 4-6 dice go in two rows
    rows = 1 if count <= 3 else 2
    size = int(min(150, lane / cols * 0.88, (TALL - 20) / rows * 1.05))
    gap = min(lane / cols, size * 1.25)
    start = 20 + (lane - gap * cols) / 2          # centre the dice in their lane
    targets = [start + gap * (i % cols) + (gap - size) / 2 for i in range(count)]
    floors = [TALL - 10 - size - (rows - 1 - i // cols) * (size * 0.92) for i in range(count)]
    rng = random.Random()
    frames, durations = [], []
    steps = 26
    font = _font(58)
    for f in range(steps + 1):
        t = f / steps
        last = f == steps
        canvas = Image.new('RGB', (WIDE, TALL), BACKGROUND)
        for i, (value, kept) in enumerate(dice):
            delay = i * 0.06                                    # dice come in one after another
            p = min(1.0, max(0.0, (t - delay) / (1 - delay)))
            ease = 1 - (1 - p) ** 3                             # fast throw that slows to a stop
            x = -size + (targets[i] + size) * ease
            hop = abs(math.sin(p * 3 * math.pi)) * (1 - p) * (70 if rows == 1 else 30)  # bounces that die down
            y = max(0, floors[i] - hop)
            spin = (1 - ease) * (8 + i) * math.pi * (1 if i % 2 else -1)
            colors = PALETTE[mood if kept else 'normal'] if last else PALETTE['normal']
            number = value if last else rng.randint(1, max(2, sides))
            tile = _die_image(sides, number, 0 if last else spin, colors, dim=last and not kept)
            tile = tile.resize((size, size), Image.LANCZOS)
            canvas.paste(tile, (int(x), int(y)), tile)
        if last:
            draw = ImageDraw.Draw(canvas)
            text = f'= {total}' if count > 1 or dice[0][0] != total else str(total)
            box = draw.textbbox((0, 0), text, font=font)
            ink = PALETTE[mood][0] if mood != 'normal' else (235, 238, 255)
            draw.text((WIDE - total_area + (total_area - (box[2] - box[0])) / 2 - box[0] - 10,
                       TALL - size / 2 - 18 - (box[3] - box[1]) / 2 - box[1]), text, font=font, fill=ink,
                      stroke_width=3, stroke_fill=(20, 20, 28))
            label = _font(18)
            caption = f'{rolled}d{sides}' if rolled > 1 else f'd{sides}'
            if rolled > count:
                caption += f' ({count} shown)'
            draw.text((14, 10), caption, font=label, fill=(181, 186, 193))
        frames.append(canvas.convert('P', palette=Image.ADAPTIVE, colors=96))
        durations.append(60000 if last else int(35 + 45 * t * t))
    out = io.BytesIO()
    frames[0].save(out, format='GIF', save_all=True, append_images=frames[1:], duration=durations, loop=1,
                   disposal=1, optimize=True)
    return out.getvalue()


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
