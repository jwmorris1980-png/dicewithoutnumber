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


SCENE_W, SCENE_H = 640, 280
SECTION_COLORS = {          # die face colour and caption colour for each kind of roll
    'hit': ((88, 101, 242), (140, 152, 255)),
    'damage': ((214, 72, 64), (255, 128, 112)),
    'healing': ((46, 160, 90), (110, 220, 150)),
    'roll': ((128, 84, 220), (186, 152, 255)),
}


def scene_title(label):
    """'George: Attack: Longsword' / 'Longsword Attack' / 'Divine Smite Radiant Damage' -> the weapon or spell name."""
    import re
    text = str(label or '').strip()
    parts = [p.strip() for p in text.split(':')]
    if len(parts) > 1:
        text = parts[-1] if parts[-1] else parts[0]
    text = re.sub(r'\s*\(DC \d+[^)]*\)', '', text)
    text = re.sub(r'(?i)\s+(attack|to hit|healing|heal|(\w+\s+)?damage)$', '', text).strip()
    return '' if text.lower() in ('attack', 'damage', 'healing', 'heal') else text[:40]


def section_kind(text):
    text = str(text or '').lower()
    if 'attack' in text or 'to hit' in text:
        return 'hit'
    if 'heal' in text:
        return 'healing'
    if 'damage' in text:
        return 'damage'
    return 'roll'


def _sized_die(sides, number, angle, colors, size, alpha=255):
    global SIZE
    old, SIZE = SIZE, size
    try:
        tile = _frame(sides, number, angle, 1.0, colors, None)
    finally:
        SIZE = old
    if alpha < 255:
        tile.putalpha(tile.getchannel('A').point(lambda a: a * alpha // 255))
    return tile


def _background():
    from PIL import ImageFilter
    bg = Image.new('RGB', (SCENE_W, SCENE_H))
    draw = ImageDraw.Draw(bg)
    for y in range(SCENE_H):  # dark gradient, a little lighter in the middle like a lit table
        k = 1 - abs(y - SCENE_H * 0.55) / SCENE_H
        draw.line([(0, y), (SCENE_W, y)], fill=(int(22 + 16 * k), int(23 + 16 * k), int(32 + 18 * k)))
    glow = Image.new('L', (SCENE_W, SCENE_H), 0)
    ImageDraw.Draw(glow).ellipse([SCENE_W * 0.1, SCENE_H * 0.35, SCENE_W * 0.9, SCENE_H * 1.1], fill=40)
    glow = glow.filter(ImageFilter.GaussianBlur(40))
    bg.paste((70, 76, 120), mask=glow)
    return bg


def _glow(color, size):
    from PIL import ImageFilter
    layer = Image.new('RGBA', (size * 2, size * 2), color + (0,))
    mask = Image.new('L', layer.size, 0)
    ImageDraw.Draw(mask).ellipse([size * 0.45, size * 0.45, size * 1.55, size * 1.55], fill=190)
    layer.putalpha(mask.filter(ImageFilter.GaussianBlur(size * 0.22)))
    return layer


def _centered(draw, x, y, text, font, fill, stroke=3):
    box = draw.textbbox((0, 0), text, font=font)
    draw.text((x - (box[2] - box[0]) / 2 - box[0], y - (box[3] - box[1]) / 2 - box[1]), text, font=font,
              fill=fill, stroke_width=stroke, stroke_fill=(14, 14, 20))


def roll_scene(parts, title=''):
    """The roll as a little scene: one section per part of the roll (e.g. TO HIT and DAMAGE), side by side.
    Each section's dice are thrown in, trail and bounce, land on their real faces with an impact ring,
    then the section's total pops up underneath. A natural 20 to hit glows gold with CRITICAL HIT!,
    a natural 1 goes red with NATURAL 1.
    parts: [{'label': 'Longsword Attack', 'sides': 20, 'faces': [(16, True)], 'total': 21, 'natural': 16}]
    Returns GIF bytes."""
    parts = [p for p in parts if p.get('sides')][:3]
    if not parts:
        return b''
    background = _background()
    n = len(parts)
    width = SCENE_W / n
    rng = random.Random()
    sections = []
    for k, part in enumerate(parts):
        sides = int(part['sides'])
        faces = list(part.get('faces') or [(part['total'], True)])
        shown = faces[:4]
        kind = section_kind(part.get('kind_text') or part.get('label'))
        mood = 'normal'
        if sides == 20 and kind in ('hit', 'roll'):
            mood = 'crit' if part.get('natural') == 20 else 'fumble' if part.get('natural') == 1 else 'normal'
        face_color, caption_color = SECTION_COLORS[kind]
        count = len(shown)
        size = int(min(110, (width - 30) / count * 0.9, 130 if n == 1 else 110))
        lane_left = width * k + (width - size * 1.15 * count) / 2
        targets = [lane_left + size * 1.15 * i + size * 0.075 for i in range(count)]
        floor = SCENE_H * 0.52 - size / 2
        caption = {'hit': 'TO HIT', 'damage': 'DAMAGE', 'healing': 'HEALING'}.get(kind) or \
            (str(part.get('label') or 'ROLL').split(':')[-1].strip().upper()[:18] or 'ROLL')
        dice_text = f'{len(faces)}d{sides}' if len(faces) > 1 else f'd{sides}'
        if len(faces) > count:
            dice_text += f' ({count} shown)'
        sections.append({'k': k, 'sides': sides, 'shown': shown, 'mood': mood, 'kind': kind, 'size': size,
                         'face': face_color, 'caption_color': caption_color, 'targets': targets, 'floor': floor,
                         'caption': caption, 'dice_text': dice_text, 'total': part['total'],
                         'start': k * 0.28, 'glow': _glow((240, 178, 50) if mood == 'crit' else (220, 50, 60), size)
                         if mood != 'normal' else None})
    if n == 1 and title and title.upper()[:18] == sections[0]['caption']:
        title = ''  # 'ATHLETICS' over 'ATHLETICS'
    throw, settle = 28, 5
    big, mid, small = _font(64 if n < 3 else 50), _font(22), _font(15)
    frames, durations = [], []
    history = {}
    for f in range(throw + settle + 1):
        t = min(1.0, f / throw)
        after = max(0, f - throw)                      # frames since everything landed
        canvas = background.copy()
        draw = ImageDraw.Draw(canvas)
        if title:
            _centered(draw, SCENE_W / 2, 20, title.upper()[:40], mid, (220, 222, 230), 2)
        for s in sections:
            k, size = s['k'], s['size']
            if k:                                       # thin divider between sections
                x = width * k
                draw.line([(x, 46), (x, SCENE_H - 16)], fill=(70, 74, 92), width=2)
            span = 1 - s['start'] - 0.12
            p_section = min(1.0, max(0.0, (t - s['start']) / span))
            landed = p_section >= 1.0
            cx = width * k + width / 2
            _centered(draw, cx, 52, s['caption'], mid, s['caption_color'], 2)
            for i, (value, kept) in enumerate(s['shown']):
                p = min(1.0, max(0.0, (p_section - i * 0.07) / (1 - i * 0.07)))
                if p <= 0:
                    continue
                ease = 1 - (1 - p) ** 3
                x = width * k - size + (s['targets'][i] - width * k + size) * ease
                y = s['floor'] - abs(math.sin(p * 3 * math.pi)) * (1 - p) * 60
                spin = (1 - ease) * (7 + i) * math.pi * (1 if (i + k) % 2 else -1)
                key = (k, i)
                if p < 1:
                    for back, alpha in ((2, 50), (1, 95)):          # motion trail
                        old = history.get(key, [])
                        if len(old) >= back:
                            ox, oy, oa = old[-back]
                            ghost = _sized_die(s['sides'], rng.randint(1, max(2, s['sides'])), oa,
                                               (s['face'], (235, 238, 255)), size, alpha)
                            canvas.paste(ghost, (int(ox), int(oy)), ghost)
                    history.setdefault(key, []).append((x, y, spin))
                    tile = _sized_die(s['sides'], rng.randint(1, max(2, s['sides'])), spin,
                                      (s['face'], (235, 238, 255)), size)
                else:
                    if s['glow'] is not None and kept:
                        g = s['glow']
                        canvas.paste(g, (int(x - size / 2), int(y - size / 2)), g)
                    colors = PALETTE[s['mood']] if s['mood'] != 'normal' and kept else (s['face'], (235, 238, 255))
                    tile = _sized_die(s['sides'], value, 0, colors, size, 255 if kept else 105)
                canvas.paste(tile, (int(x), int(y)), tile)
            if landed:
                frames_since = f - (s['start'] + span) * throw if t < 1 else (throw - (s['start'] + span) * throw) + after
                pop = max(1.0, 1.45 - 0.15 * frames_since)          # total pops in, then settles
                if frames_since < 4:                                # impact ring
                    r = size * (0.6 + 0.25 * frames_since)
                    ring_y = s['floor'] + size / 2
                    draw.ellipse([cx - r * 1.6, ring_y - r * 0.5, cx + r * 1.6, ring_y + r * 0.5],
                                 outline=s['caption_color'], width=max(1, 4 - int(frames_since)))
                ink = {'crit': (250, 196, 70), 'fumble': (240, 80, 90)}.get(s['mood'], (240, 242, 255))
                font = _font(int((64 if n < 3 else 50) * pop))
                _centered(draw, cx, SCENE_H - 52, str(s['total']), font, ink, 4)
                _centered(draw, cx, SCENE_H - 14, s['dice_text'], small, (150, 155, 170), 2)
                if s['mood'] != 'normal':
                    banner = 'CRITICAL HIT!' if s['mood'] == 'crit' else 'NATURAL 1'
                    _centered(draw, cx, 82, banner, mid, ink, 3)
        frames.append(canvas.convert('P', palette=Image.ADAPTIVE, colors=128))
        last = f == throw + settle
        durations.append(60000 if last else (45 if f < throw else 70))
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
