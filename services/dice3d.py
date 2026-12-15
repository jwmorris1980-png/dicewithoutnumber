"""Real 3D dice for roll messages: ray-cast polyhedra (d4, d6, d8, d10, d12, d20) with lighting,
glossy bevelled edges and numbers on their faces, thrown across a lit table. They tumble, bounce,
cast soft shadows, kick up sparks when they land and settle with the rolled number facing up.
A natural 20 bursts gold and shakes the screen; a natural 1 flares red.

roll_scene_3d(parts, title) -> GIF bytes. Each part (e.g. TO HIT and DAMAGE) gets its own section.
Each die is ray-cast at twice the output size inside its own box and scaled down, so edges are smooth
while the work stays proportional to the dice, not the picture. Needs numpy and Pillow.
"""
import io
import math
import random
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT_W, OUT_H = 720, 360
SS = 2                                   # supersampling inside each die's box
FOCAL = 1500.0                           # output pixels
CX, CY = OUT_W / 2, OUT_H * 0.40
Z0 = 30.0                                # distance of the table from the camera
PX_PER_UNIT = FOCAL / Z0                 # output pixels per world unit at the table
REST_SY = OUT_H * 0.50                   # where dice come to rest on screen (their centres)
PHI = (1 + 5 ** 0.5) / 2

SECTION = {                              # die colour (RGB 0-1), label colour
    'hit': ((0.10, 0.20, 0.78), (150, 165, 255)),
    'damage': ((0.78, 0.07, 0.06), (255, 140, 120)),
    'healing': ((0.05, 0.55, 0.28), (120, 230, 160)),
    'roll': ((0.40, 0.16, 0.78), (195, 165, 255)),
}
GOLD = (0.98, 0.70, 0.16)
RED = (0.85, 0.08, 0.12)


# ---------------------------------------------------------------- geometry
def _hull_faces(verts):
    """Faces of a convex polyhedron: lists of vertex indices, ordered around each face."""
    v = np.asarray(verts, float)
    n = len(v)
    faces, seen = [], set()
    for i in range(n):
        for j in range(i + 1, n):
            for k in range(j + 1, n):
                normal = np.cross(v[j] - v[i], v[k] - v[i])
                if np.linalg.norm(normal) < 1e-9:
                    continue
                normal /= np.linalg.norm(normal)
                d = normal @ v[i]
                side = v @ normal - d
                if np.all(side >= -1e-6):
                    normal, d, side = -normal, -d, -side
                elif not np.all(side <= 1e-6):
                    continue
                members = tuple(sorted(np.where(np.abs(side) < 1e-6)[0]))
                if members in seen:
                    continue
                seen.add(members)
                centre = v[list(members)].mean(axis=0)
                ref = v[members[0]] - centre
                ref /= np.linalg.norm(ref)
                other = np.cross(normal, ref)
                faces.append(sorted(members, key=lambda m: math.atan2((v[m] - centre) @ other,
                                                                     (v[m] - centre) @ ref)))
    return faces


def _shape_vertices(kind):
    if kind == 4:
        return [(1, 1, 1), (1, -1, -1), (-1, 1, -1), (-1, -1, 1)]
    if kind == 6:
        return [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    if kind == 8:
        return [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]
    if kind == 10:
        h, c = 1.3, math.cos(math.radians(36))
        z0 = h * (1 - c) / (1 + c)
        verts = [(0, 0, h), (0, 0, -h)]
        verts += [(math.cos(math.radians(72 * k)), math.sin(math.radians(72 * k)), z0) for k in range(5)]
        verts += [(math.cos(math.radians(72 * k + 36)), math.sin(math.radians(72 * k + 36)), -z0) for k in range(5)]
        return verts
    if kind == 12:
        verts = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
        for a in (-1, 1):
            for b in (-1, 1):
                verts += [(0, a / PHI, b * PHI), (a / PHI, b * PHI, 0), (a * PHI, 0, b / PHI)]
        return verts
    verts = []                                         # d20
    for a in (-1, 1):
        for b in (-1, 1):
            verts += [(0, a, b * PHI), (a, b * PHI, 0), (a * PHI, 0, b)]
    return verts


@lru_cache(maxsize=None)
def shape(kind):
    """Unit-radius geometry for a die: faces, normals, centroids, each face's number 'up', inradius."""
    v = np.asarray(_shape_vertices(kind), float)
    v /= np.linalg.norm(v, axis=1).max()
    faces = _hull_faces(v)
    normals, centres, ups, sizes = [], [], [], []
    for f in faces:
        pts = v[f]
        c = pts.mean(axis=0)
        n = np.cross(pts[1] - pts[0], pts[2] - pts[0])
        n /= np.linalg.norm(n)
        if n @ c < 0:
            n = -n
        dist = np.linalg.norm(pts - c, axis=1)
        if len(f) == 4 and dist.max() - dist.min() > 1e-3:       # d10 kite: number points at the far tip
            up = pts[dist.argmax()] - c
        elif len(f) % 2 == 0:                                    # square: number square to an edge
            up = (pts[0] + pts[1]) / 2 - c
        else:                                                    # triangle / pentagon: towards a corner
            up = pts[0] - c
        up -= (up @ n) * n
        up /= np.linalg.norm(up)
        edge_mid = [np.linalg.norm((pts[i] + pts[(i + 1) % len(f)]) / 2 - c) for i in range(len(f))]
        normals.append(n), centres.append(c), ups.append(up), sizes.append(min(edge_mid))
    return {'faces': faces, 'normals': np.array(normals), 'centres': np.array(centres),
            'ups': np.array(ups), 'inradius': np.array(sizes)}


def geometry_for(sides):
    return sides if sides in (4, 6, 8, 10, 12, 20) else (10 if sides == 100 else 20)


# ---------------------------------------------------------------- maths helpers
def _axis_angle(axis, angle):
    axis = np.asarray(axis, float)
    axis = axis / np.linalg.norm(axis)
    x, y, z = axis
    c, s, t = math.cos(angle), math.sin(angle), 1 - math.cos(angle)
    return np.array([[t * x * x + c, t * x * y - s * z, t * x * z + s * y],
                     [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
                     [t * x * z - s * y, t * y * z + s * x, t * z * z + c]])


def _resting_rotation(geo, face, tilt_up=0.42, twist=0.0):
    """Turn `face` towards the camera (tilted up, as if lying on the table) with its number upright."""
    n_t = np.array([0.0, -tilt_up, -1.0])
    n_t /= np.linalg.norm(n_t)
    up_t = np.array([0.0, -1.0, 0.0])
    up_t -= (up_t @ n_t) * n_t
    up_t /= np.linalg.norm(up_t)
    n_f, u_f = geo['normals'][face], geo['ups'][face]
    a = np.stack([u_f, np.cross(n_f, u_f), n_f], axis=1)
    b = np.stack([up_t, np.cross(n_t, up_t), n_t], axis=1)
    rot = b @ a.T
    if twist:
        rot = _axis_angle(n_t, twist) @ rot
    return rot


@lru_cache(maxsize=64)
def _font(size):
    for name in ('arialbd.ttf', 'seguibl.ttf', 'DejaVuSans-Bold.ttf', 'arial.ttf'):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=256)
def _glyph(text, px=150):
    """Number as a float alpha mask (square), underlined for 6 and 9 like real dice."""
    size = int(px * 1.25)
    img = Image.new('L', (size, size), 0)
    draw = ImageDraw.Draw(img)
    font = _font(int(px * (1.0 if len(text) == 1 else 0.78 if len(text) == 2 else 0.6)))
    box = draw.textbbox((0, 0), text, font=font)
    x = (size - (box[2] - box[0])) / 2 - box[0]
    y = (size - (box[3] - box[1])) / 2 - box[1]
    draw.text((x, y), text, font=font, fill=255)
    if text in ('6', '9'):
        draw.rectangle([size * 0.36, y + box[3] + 6, size * 0.64, y + box[3] + 14], fill=255)
    return np.asarray(img.filter(ImageFilter.GaussianBlur(0.6)), np.float32) / 255.0


# ---------------------------------------------------------------- one die
KEY_LIGHT = np.array([-22.0, -14.0, 4.0])     # up and to the left, just behind the camera
FILL_LIGHT = np.array([16.0, -6.0, 12.0])
RIM_LIGHT = np.array([4.0, -20.0, 60.0])      # behind the dice: rims catch light


def _dots(a, b):
    """a (N, 3) . b (M, 3) -> (N, M) with plain element-wise maths. A matrix product here would go
    through BLAS, which can lock up when several render threads call it at once."""
    return a[:, 0:1] * b[None, :, 0] + a[:, 1:2] * b[None, :, 1] + a[:, 2:3] * b[None, :, 2]


def die_sprite(die):
    """Ray-cast one die. Returns (RGBA image at output size, left, top) or None if off-screen."""
    geo = die['geo']
    rot, centre, scale = die['rot'], die['pos'], die['scale']
    normals = np.einsum('ij,kj->ik', geo['normals'], rot)
    centres = centre + scale * np.einsum('ij,kj->ik', geo['centres'], rot)
    plane_d = np.einsum('ij,ij->i', normals, centres)
    focal = FOCAL * SS
    sx, sy = CX + FOCAL * centre[0] / centre[2], CY + FOCAL * centre[1] / centre[2]
    sr = FOCAL * scale / (centre[2] - scale) + 3
    left, top = int(math.floor(sx - sr)), int(math.floor(sy - sr))
    size = int(math.ceil(2 * sr)) + 1
    if left >= OUT_W or top >= OUT_H or left + size <= 0 or top + size <= 0:
        return None
    n_px = size * SS
    grid = (np.arange(n_px, dtype=np.float32) + 0.5) / SS
    gx, gy = np.meshgrid(left + grid, top + grid)
    dirs = np.stack([(gx - CX) / FOCAL, (gy - CY) / FOCAL, np.ones_like(gx)], axis=-1).reshape(-1, 3)
    # Ray / convex polyhedron: the hit is the farthest entry through a camera-facing plane, kept only
    # if it lies inside every plane.
    front = np.nonzero(np.einsum('ij,j->i', normals, -centre) > -scale * 1.2)[0]    # faces that can face the camera
    denom = _dots(dirs, normals[front])
    with np.errstate(divide='ignore', invalid='ignore'):
        t = np.where(denom < 0, plane_d[front][None, :] / denom, -np.inf)
    best_i = t.argmax(axis=1)
    rows = np.arange(len(dirs))
    best = t[rows, best_i]
    second = np.partition(t, -2, axis=1)[:, -2] if len(front) > 1 else np.full(len(dirs), -np.inf)
    p_all = dirs * best[:, None]
    inside = np.all(_dots(p_all, normals) - plane_d[None, :] <= 1e-4 * scale, axis=1) & np.isfinite(best)
    idx = np.nonzero(inside)[0]
    rgba = np.zeros((n_px * n_px, 4), np.float32)
    if len(idx):
        face = front[best_i[idx]]
        tt = best[idx]
        p = p_all[idx]
        n = normals[face]
        edge = np.clip(1 - (tt - second[idx]) * 7 / scale, 0, 1) ** 2      # near an edge: bevel shine
        view = -p / np.linalg.norm(p, axis=1, keepdims=True)
        base = np.asarray(die['colour'], np.float32)
        light = np.full(len(idx), 0.12, np.float32)
        spec = np.zeros(len(idx), np.float32)
        for lpos, strength, shine, power in ((KEY_LIGHT, 0.95, 0.55, 90), (FILL_LIGHT, 0.35, 0.25, 40),
                                             (RIM_LIGHT, 0.0, 0.7, 12)):
            l = lpos - p
            l /= np.linalg.norm(l, axis=1, keepdims=True)
            light += strength * np.clip(np.einsum('ij,ij->i', n, l), 0, 1)
            half = l + view
            half /= np.linalg.norm(half, axis=1, keepdims=True)
            spec += shine * np.clip(np.einsum('ij,ij->i', n, half), 0, 1) ** power
        facing = np.clip(np.einsum('ij,ij->i', n, view), 0, 1)
        fresnel = (1 - facing) ** 3
        depth = np.clip((p[:, 1] - centre[1]) / scale, -1, 1)            # a touch darker underneath
        colour = base[None, :] * (light * (1 - 0.18 * depth))[:, None]
        # Numbers: each hit point in its face's 2D frame samples that face's glyph.
        ups = np.einsum('ij,kj->ik', geo['ups'][face], rot)
        rights = np.cross(ups, n)
        rel = p - centres[face]
        span = scale * geo['inradius'][face] * die['glyph_scale']
        gu = np.einsum('ij,ij->i', rel, ups) / span
        gv = np.einsum('ij,ij->i', rel, rights) / span
        ink = np.zeros(len(idx), np.float32)
        for f_id in np.unique(face):
            sel = face == f_id
            glyph = _glyph(die['labels'][f_id])
            g = glyph.shape[0]
            row = ((0.5 - gu[sel] * 0.5) * (g - 1)).round().astype(int)
            col = ((0.5 + gv[sel] * 0.5) * (g - 1)).round().astype(int)
            ok = (row >= 0) & (row < g) & (col >= 0) & (col < g)
            vals = np.zeros(sel.sum(), np.float32)
            vals[ok] = glyph[row[ok], col[ok]]
            ink[sel] = vals
        ink_rgb = np.asarray(die['ink'], np.float32)
        colour = colour * (1 - ink[:, None]) + (ink_rgb[None, :] * (0.45 + 0.65 * light[:, None])) * ink[:, None]
        colour += base[None, :] * (0.30 * (1 - facing) ** 1.5)[:, None]          # light glowing through the resin
        colour += spec[:, None] * 1.05 + fresnel[:, None] * 0.16 * (base[None, :] + 0.5)
        colour = colour * (1 - edge[:, None] * 0.6) + edge[:, None] * (base[None, :] * 0.45 + 0.5)
        rgba[idx, :3] = np.clip(colour, 0, 1) ** (1 / 1.08)
        rgba[idx, 3] = die.get('opacity', 1.0)
    img = Image.fromarray((rgba.reshape(n_px, n_px, 4) * 255).astype(np.uint8), 'RGBA')
    img = img.convert('RGBa').resize((size, size), Image.LANCZOS).convert('RGBA')
    return img, left, top


# ---------------------------------------------------------------- background and effects
# The dice tray, in output pixels: green felt floor, the inner faces of its wooden walls, the rim on top
# of the walls, and the table beyond. Seen from the front and above, so the far side is narrower.
FELT = [(92, 70), (640, 60), (700, 320), (22, 326)]
WALL_TOP = [(74, 36), (660, 26), (722, 322), (0, 328)]
RIM_OUT = [(48, 10), (688, 0), (752, 350), (-30, 356)]
SHADOW_RGB = (2, 9, 5)


def _noise(rng, shape, blur):
    img = Image.fromarray(np.clip(rng.normal(128, 50, shape), 0, 255).astype(np.uint8))
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    a = np.asarray(img, np.float32) / 255 - 0.5
    return a / (np.abs(a).max() + 1e-6) * 0.5


def _wood(rng, w, h, vertical=False):
    """Warm wood with wavy grain (float RGB 0-1)."""
    if vertical:
        return np.transpose(_wood(rng, h, w), (1, 0, 2))
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    warp = _noise(rng, (h, w), 40) * 30 + _noise(rng, (h, w), 8) * 3
    grain = 0.5 + 0.5 * np.sin((ys + warp) * 0.45 + xs * 0.004)
    rings = 0.5 + 0.5 * np.sin((ys + warp * 2.2) * 0.07)
    fine = _noise(rng, (h, w), 0.7) * 0.6
    tone = np.clip(0.45 * grain ** 3 + 0.35 * rings + fine * 0.5 + 0.2, 0, 1)
    dark, light = np.array([0.13, 0.065, 0.03]), np.array([0.42, 0.22, 0.10])
    return dark + (light - dark) * tone[..., None]


def _felt(rng, w, h):
    base = np.array([0.065, 0.235, 0.15])
    fibres = _noise(rng, (h, w), 0.5) * 0.36 + _noise(rng, (h, w), 1.3) * 0.16
    mottle = _noise(rng, (h, w), 30) * 0.16
    return base * (1 + fibres + mottle)[..., None]


def _poly_mask(points, scale, size):
    mask = Image.new('L', size, 0)
    ImageDraw.Draw(mask).polygon([(x * scale, y * scale) for x, y in points], fill=255)
    return np.asarray(mask, np.float32) / 255


@lru_cache(maxsize=2)
def _table():
    """The felt dice tray, lamp-lit from the upper left, with a camera's soft focus at the far and near edges."""
    s = 2
    w, h = OUT_W * s, OUT_H * s
    rng = np.random.default_rng(11)
    img = _wood(rng, w, h) * 0.45                                       # table beyond the tray: darker
    rim_h, rim_v = _wood(rng, w, h), _wood(rng, w, h, vertical=True)
    rim = _poly_mask(RIM_OUT, s, (w, h))
    sides = np.maximum(_poly_mask([RIM_OUT[0], WALL_TOP[0], WALL_TOP[3], RIM_OUT[3]], s, (w, h)),
                       _poly_mask([WALL_TOP[1], RIM_OUT[1], RIM_OUT[2], WALL_TOP[2]], s, (w, h)))
    rim_wood = rim_h * (1 - sides[..., None]) + rim_v * sides[..., None]
    img = img * (1 - rim[..., None]) + rim_wood * 1.05 * rim[..., None]
    f, t = FELT, WALL_TOP
    walls = (([t[0], t[1], f[1], f[0]], 0.70, False),                  # far wall, facing us
             ([t[0], f[0], f[3], t[3]], 0.38, True),                    # left wall, in its own shadow
             ([f[1], t[1], t[2], f[2]], 0.95, True),                    # right wall, catching the lamp
             ([f[3], f[2], t[2], t[3]], 0.55, False))
    for points, shade, vertical in walls:
        m = _poly_mask(points, s, (w, h))[..., None]
        img = img * (1 - m) + (rim_v if vertical else rim_h) * shade * m
    felt_mask = _poly_mask(FELT, s, (w, h))
    felt = _felt(rng, w, h)
    # Walls shade the felt along its edges, most on the left and far sides (the lamp is up and to the left).
    shifted = Image.fromarray((felt_mask * 255).astype(np.uint8)).transform(
        (w, h), Image.AFFINE, (1, 0, -18 * s, 0, 1, -14 * s))
    near_wall = np.asarray(shifted.filter(ImageFilter.GaussianBlur(16 * s)), np.float32) / 255
    contact = np.asarray(Image.fromarray((felt_mask * 255).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(4 * s)), np.float32) / 255
    felt = felt * (0.35 + 0.65 * near_wall * contact)[..., None]
    img = img * (1 - felt_mask[..., None]) + felt * felt_mask[..., None]
    # Bevelled edges: a highlight along the inner lip of the rim, a dark line at its outer edge.
    draw_hi = Image.new('L', (w, h), 0)
    d = ImageDraw.Draw(draw_hi)
    d.line([(x * s, y * s) for x, y in WALL_TOP + WALL_TOP[:1]], fill=150, width=2 * s)
    hi = np.asarray(draw_hi.filter(ImageFilter.GaussianBlur(1.2 * s)), np.float32)[..., None] / 255
    img = img + hi * np.array([0.35, 0.24, 0.14])
    # Lamp light: warm pool on the tray, falling off into the corners.
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    pool = np.exp(-(((xs - w * 0.42) / (w * 0.50)) ** 2 + ((ys - h * 0.48) / (h * 0.62)) ** 2))
    img = img * (0.30 + 1.05 * pool)[..., None] * np.array([1.08, 1.0, 0.86])
    out = Image.fromarray((np.clip(img, 0, 1) ** (1 / 1.05) * 255).astype(np.uint8))
    # Shallow depth of field: the far wall and the nearest edge go soft.
    blurred = np.asarray(out.filter(ImageFilter.GaussianBlur(2.6 * s)), np.float32)
    focus = np.clip((np.abs(ys - h * 0.55) - h * 0.24) / (h * 0.22), 0, 1)[..., None]
    out = np.asarray(out, np.float32) * (1 - focus) + blurred * focus
    return Image.fromarray(out.astype(np.uint8)).resize((OUT_W, OUT_H), Image.LANCZOS)


@lru_cache(maxsize=64)
def _shadow_mask(rx, ry):
    rx, ry = max(2, rx), max(2, ry)
    img = Image.new('L', (rx * 4, ry * 4), 0)
    ImageDraw.Draw(img).ellipse([rx, ry, rx * 3, ry * 3], fill=255)
    return img.filter(ImageFilter.GaussianBlur(max(2, ry * 0.7)))


@lru_cache(maxsize=64)
def _glow(radius, colour):
    """Soft additive light as an RGB image (black = nothing)."""
    size = int(radius * 2)
    ys, xs = np.mgrid[0:size, 0:size].astype(np.float32)
    d = np.sqrt((xs - radius) ** 2 + (ys - radius) ** 2) / radius
    a = np.clip(1 - d, 0, 1) ** 2.2
    return Image.fromarray((a[..., None] * np.asarray(colour)[None, None, :] * 255).astype(np.uint8))


def _add(frame, light, cx, cy, strength):
    from PIL import ImageChops
    if strength <= 0.02:
        return
    if strength < 0.99:
        light = Image.eval(light, lambda v, s=strength: int(v * s))
    x, y = int(cx - light.width / 2), int(cy - light.height / 2)
    box = (max(0, x), max(0, y), min(OUT_W, x + light.width), min(OUT_H, y + light.height))
    if box[2] <= box[0] or box[3] <= box[1]:
        return
    region = frame.crop(box)
    piece = light.crop((box[0] - x, box[1] - y, box[2] - x, box[3] - y))
    frame.paste(ImageChops.add(region, piece), box)


# ---------------------------------------------------------------- the scene
def _kind(text):
    text = str(text or '').lower()
    if 'attack' in text or 'to hit' in text:
        return 'hit'
    if 'heal' in text:
        return 'healing'
    if 'damage' in text:
        return 'damage'
    return 'roll'


def _ease_out(t):
    return 1 - (1 - t) ** 3


def _plan(parts, rng):
    """Lay out each section's dice and give each a throw: start, landing spot and time, spin, and
    face labels with the rolled value on the face that ends up on top."""
    n = len(parts)
    total_dice = sum(min(4, len(p.get('faces') or [1])) for p in parts)
    per_cap = 4 if total_dice <= 6 else 2
    sections, dice = [], []
    rest_y = (REST_SY - CY) / FOCAL * Z0
    for k, part in enumerate(parts):
        kind = _kind(part.get('kind_text') or part.get('label'))
        sides = int(part['sides'])
        faces = list(part.get('faces') or [(part['total'], True)])
        shown = faces[:per_cap]
        mood = 'normal'
        if sides == 20 and kind in ('hit', 'roll'):
            nat = part.get('natural')
            mood = 'crit' if nat == 20 else 'fumble' if nat == 1 else 'normal'
        colour, label_colour = SECTION[kind]
        width = OUT_W / n
        centre_px = width * k + width / 2
        count = len(shown)
        diameter_px = min(132, width * 0.86 / count / 1.12)
        scale = diameter_px / 2 / PX_PER_UNIT
        spacing = diameter_px * 1.12 / PX_PER_UNIT
        geo_kind = geometry_for(sides)
        geo = shape(geo_kind)
        for i, (value, kept) in enumerate(shown):
            target_x = (centre_px - CX) / PX_PER_UNIT + (i - (count - 1) / 2) * spacing
            face_count = len(geo['faces'])
            top_face = rng.randrange(face_count)
            if sides == geo_kind:
                pool = [v for v in range(1, face_count + 1) if v != value]
            else:
                pool = [rng.randint(1, max(2, sides)) for _ in range(face_count)]
            rng.shuffle(pool)
            labels = [str(value) if f == top_face else str(pool[f % len(pool)]) for f in range(face_count)]
            die_colour, ink = colour, (1.0, 0.97, 0.92)
            if kept and mood == 'crit':
                die_colour, ink = GOLD, (0.28, 0.13, 0.0)
            elif kept and mood == 'fumble':
                die_colour = RED
            delay = 0.12 * k + 0.05 * i
            start_x = target_x + rng.uniform(-3.5, 3.5)
            dice.append({
                'geo': geo, 'labels': labels, 'colour': die_colour, 'ink': ink,
                'glyph_scale': 1.15 if geo_kind in (4, 8, 20) else 1.0,
                'scale': scale, 'kept': kept, 'mood': mood if kept else 'normal', 'section': k,
                'start': np.array([start_x, rest_y - rng.uniform(11, 13), Z0 + rng.uniform(1, 4)]),
                'target': np.array([target_x, rest_y, Z0]),
                'delay': delay, 'land': min(0.9, 0.66 + delay),
                'axis': np.array([rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)]),
                'spin': rng.uniform(3.5, 5.5) * math.pi * rng.choice((-1, 1)),
                'rest': _axis_angle((0, 1, 0), rng.choice((-1, 1)) * (0.5 if geo_kind in (4, 6) else 0.0))
                        @ _resting_rotation(geo, top_face, twist=rng.uniform(-0.1, 0.1)),
                'wobble_axis': np.array([1.0, 0.0, rng.uniform(-0.3, 0.3)]),
            })
        sections.append({'kind': kind, 'label_colour': label_colour, 'mood': mood, 'total': part['total'],
                         'caption': {'hit': 'TO HIT', 'damage': 'DAMAGE', 'healing': 'HEALING'}.get(kind)
                         or (str(part.get('label') or 'ROLL').split(':')[-1].strip().upper()[:18] or 'ROLL'),
                         'dice_text': (f'{len(faces)}d{sides}' if len(faces) > 1 else f'd{sides}')
                         + (f'  ({len(shown)} shown)' if len(faces) > len(shown) else ''),
                         'centre': centre_px, 'width': width,
                         'land': max(d['land'] for d in dice if d['section'] == k)})
    return sections, dice


def _pose(die, t):
    """Position, rotation and settled? of a die at time t (0..1 = the throw; settling continues past 1)."""
    d0, land = die['delay'], die['land']
    if t <= d0:
        return None
    if t < land:
        p = (t - d0) / (land - d0)
        e = _ease_out(p)
        pos = die['start'] + (die['target'] - die['start']) * e
        fall = max(0.0, 1 - p / 0.5)                       # drops onto the table in the first half
        bounce = 0.0
        if p >= 0.5:
            q = (p - 0.5) / 0.5
            bounce = abs(math.sin(q * 2 * math.pi)) * (1 - q) ** 1.5 * 1.8
        pos = pos.copy()
        pos[1] = die['target'][1] - (die['target'][1] - die['start'][1]) * fall ** 2 - bounce
        rot = _axis_angle(die['axis'], die['spin'] * (1 - e) ** 1.6) @ die['rest']
        return pos, rot, False
    tau = t - land
    if tau > 0.18:
        return die['target'], die['rest'], True
    wobble = 0.2 * math.exp(-tau * 16) * math.sin(tau * 62)
    return die['target'], _axis_angle(die['wobble_axis'], wobble) @ die['rest'], False


_POOL = None


def _render_all(dice, frame_count, throw_frames):
    """Ray-cast every die in every frame up front, spread over CPU cores (numpy lets go of the GIL
    while it works). A die that has come to rest is drawn once and reused."""
    global _POOL
    jobs = {}
    for f in range(frame_count):
        t = f / throw_frames
        for i, die in enumerate(dice):
            pose = _pose(die, t)
            if pose is None:
                continue
            pos, rot, settled = pose
            key = ('rest', i) if settled else (f, i)
            if key not in jobs:
                opacity = 1.0 if die['kept'] or t < die['land'] + 0.12 else 0.42
                jobs[key] = dict(die, pos=pos, rot=rot, opacity=opacity)
    if _POOL is None:
        import os
        from concurrent.futures import ThreadPoolExecutor
        _POOL = ThreadPoolExecutor(max_workers=max(1, min(6, (os.cpu_count() or 2) - 1)),
                                   thread_name_prefix='dice3d')
    keys = list(jobs)
    return dict(zip(keys, _POOL.map(die_sprite, (jobs[k] for k in keys))))


def roll_scene_3d(parts, title='', seed=None):
    parts = [p for p in parts if p.get('sides')][:3]
    if not parts:
        return b''
    rng = random.Random(seed)
    sections, dice = _plan(parts, rng)
    table = _table()
    throw_frames, settle_frames = 36, 14
    frames, durations = [], []
    sparks = []                                    # [x, y, vx, vy, life, colour, radius]
    shake_until, landed = -1, set()
    big = _font(int(60 if len(sections) < 3 else 46))
    mid, small = _font(20), _font(14)
    sprites = _render_all(dice, throw_frames + settle_frames, throw_frames)
    for f in range(throw_frames + settle_frames):
        t = f / throw_frames
        frame = table.copy()
        visible = []
        for i, die in enumerate(dice):
            pose = _pose(die, t)
            if pose is None:
                continue
            die['pos'], die['rot'], settled = pose
            die['opacity'] = 1.0 if die['kept'] or t < die['land'] + 0.12 else 0.42
            visible.append((i, die, settled))
            # contact shadow on the table, smaller and fainter while the die is in the air
            height = max(0.0, die['target'][1] - die['pos'][1])
            sx = CX + FOCAL * die['pos'][0] / die['pos'][2] + die['scale'] * PX_PER_UNIT * (0.22 + 0.15 * height)
            sy = REST_SY + die['scale'] * PX_PER_UNIT * 0.62
            rx = int(die['scale'] * PX_PER_UNIT * (0.95 + 0.12 * height))
            ry = max(3, int(rx * 0.34))
            mask = _shadow_mask(rx, ry)
            strength = int(215 / (1 + 0.5 * height))
            mask = Image.eval(mask, lambda v, s=strength: v * s // 255)
            frame.paste(SHADOW_RGB, (int(sx - mask.width / 2), int(sy - mask.height / 2)), mask)
            if i not in landed and t >= die['land']:
                landed.add(i)
                hot = die['mood'] == 'crit'
                colour = (1.0, 0.78, 0.3) if hot else (1.0, 0.35, 0.3) if die['mood'] == 'fumble' else \
                    tuple(min(1.0, c * 0.5 + 0.5) for c in die['colour'])
                bx = CX + FOCAL * die['target'][0] / die['target'][2]
                for _ in range(36 if hot else 0):
                    ang = rng.uniform(math.pi * 1.05, math.pi * 1.95)
                    speed = rng.uniform(3, 11 if hot else 7)
                    sparks.append([bx + rng.uniform(-30, 30), sy - 4, math.cos(ang) * speed,
                                   math.sin(ang) * speed, 1.0, colour, rng.choice((3, 4, 5, 6) if hot else (3, 4))])
                if hot:
                    shake_until = f + 6
        for s in sections:                          # crit / natural 1: light burst behind the section
            if s['mood'] != 'normal' and t >= s['land']:
                age = (t - s['land']) * throw_frames
                pulse = 0.55 * math.exp(-age / 4)
                colour = (1.0, 0.70, 0.18) if s['mood'] == 'crit' else (0.95, 0.12, 0.12)
                _add(frame, _glow(int(min(s['width'] * 0.48, 170)), colour), s['centre'], REST_SY, pulse)
        for i, die, settled in sorted(visible, key=lambda v: -v[1]['pos'][2]):
            sprite = sprites.get((f, i)) or sprites.get(('rest', i))
            if sprite:
                img, left, top = sprite
                frame.alpha_composite(img, (left, top)) if frame.mode == 'RGBA' else \
                    frame.paste(img, (left, top), img)
        alive = []
        for sp in sparks:                           # sparks: fly, fall, fade
            x, y, vx, vy, life, colour, radius = sp
            if life > 0:
                _add(frame, _glow(radius * 2, colour), x, y, life)
                sp[0], sp[1], sp[3], sp[4] = x + vx, y + vy, vy + 0.8, life - 0.075
                alive.append(sp)
        sparks = alive
        if f < shake_until:
            frame = Image.fromarray(np.roll(np.roll(np.asarray(frame), rng.randint(-4, 4), axis=0),
                                            rng.randint(-6, 6), axis=1))
        _overlay(frame, sections, title, t, throw_frames, big, mid, small)
        frames.append(frame)
        durations.append(30)
    durations[-1] = 60000
    return _encode(frames, durations)


def _text(draw, x, y, text, font, fill, stroke=3):
    box = draw.textbbox((0, 0), text, font=font)
    draw.text((x - (box[2] - box[0]) / 2 - box[0], y - (box[3] - box[1]) / 2 - box[1]), text, font=font,
              fill=fill, stroke_width=stroke, stroke_fill=(8, 8, 14))


def _overlay(frame, sections, title, t, throw_frames, big, mid, small):
    draw = ImageDraw.Draw(frame, 'RGBA')
    if title:
        _text(draw, OUT_W / 2, 18, title.upper()[:40], mid, (245, 226, 190), 3)
    for k, s in enumerate(sections):
        cx = s['centre']
        cap = s['caption']
        box = draw.textbbox((0, 0), cap, font=mid)
        w = box[2] - box[0] + 26
        colour = s['label_colour']
        draw.rounded_rectangle([cx - w / 2, 38, cx + w / 2, 66], radius=14, fill=(10, 8, 6, 150),
                               outline=colour + (170,), width=2)
        _text(draw, cx, 52, cap, mid, colour, 2)
        if t >= s['land']:
            age = (t - s['land']) * throw_frames
            pop = 1 + 0.55 * math.exp(-age / 2.2)
            ink = {'crit': (255, 205, 80), 'fumble': (255, 90, 95)}.get(s['mood'], (245, 247, 255))
            _text(draw, cx, OUT_H - 52, str(s['total']), _font(int(big.size * pop)), ink, 5)
            _text(draw, cx, OUT_H - 14, s['dice_text'], small, (225, 205, 170), 2)
            if s['mood'] != 'normal':
                banner = 'CRITICAL HIT!' if s['mood'] == 'crit' else 'NATURAL 1'
                _text(draw, cx, 86, banner, _font(int(24 * (1 + 0.3 * math.exp(-age / 3)))), ink, 4)


@lru_cache(maxsize=2)
def _table_indexed():
    """The tray, smoothly dithered once into its own 104 colours (palette slots 0-103)."""
    bg_pal = _table().quantize(colors=104, method=Image.Quantize.MEDIANCUT)
    indexed = _table().quantize(palette=bg_pal, dither=Image.Dither.FLOYDSTEINBERG)
    return np.asarray(indexed), bg_pal.getpalette()[:104 * 3]


def _encode(frames, durations):
    """GIF with one shared palette: 104 colours for the tray (dithered once, so it stays smooth and
    identical in every frame) and 151 for the dice, text and light, from the busiest frames."""
    bg_index, bg_colours = _table_indexed()
    table = np.asarray(_table())
    sample = Image.new('RGB', (OUT_W, OUT_H * 3))
    for i, fr in enumerate((frames[len(frames) // 3], frames[len(frames) * 2 // 3], frames[-1])):
        sample.paste(fr, (0, OUT_H * i))
    fg = sample.quantize(colors=151, method=Image.Quantize.MEDIANCUT).getpalette()[:151 * 3]
    palette = Image.new('P', (1, 1))
    palette.putpalette(bg_colours + fg + [0, 0, 0] * (256 - 255))
    out_frames = []
    for fr in frames:
        q = np.asarray(fr.quantize(palette=palette, dither=Image.Dither.NONE)).copy()
        untouched = np.all(np.asarray(fr) == table, axis=-1)
        q[untouched] = bg_index[untouched]
        img = Image.fromarray(q, 'P')
        img.putpalette(palette.getpalette())
        out_frames.append(img)
    out = io.BytesIO()
    out_frames[0].save(out, format='GIF', save_all=True, append_images=out_frames[1:], duration=durations,
                       loop=1, optimize=True, disposal=1)
    return out.getvalue()
