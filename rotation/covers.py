"""Covers for the playlists Rotation keeps.

Navidrome gives a playlist a collage of its first album covers. For a list
that is a chart - "Top 25 of the last 7 days", "Top Songs 2026" - a picture
that says so reads better: a field of two strong colours with a record's
grooves in it, the number large in white, the span it covers top left and
Rotation's mark top right. Nothing but Pillow and numpy; the typeface is
Inter (SIL Open Font License, fonts/).
"""
import colorsys
import hashlib
import math
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fonts", "InterVariable.ttf")
SIDE = 1000
# Counted up when the drawing changes, so covers drawn before are redrawn.
DESIGN = 1


# ---------------------------------------------------------------- colour

def _rgb(h, s, v):
    return np.array(colorsys.hsv_to_rgb(h % 1.0, min(max(s, 0), 1), min(max(v, 0), 1)))


def palette(hue, second=None):
    """Five colours round a hue: the ground, three lights and a depth.
    `second` pulls two of them towards another hue - two-coloured covers."""
    other = hue + 0.13 if second is None else second
    return [
        _rgb(hue, 0.86, 0.60),           # ground
        _rgb(hue + 0.05, 0.78, 0.98),    # light, the hue's own
        _rgb(other, 0.82, 0.95),         # the neighbour
        _rgb(other + 0.06, 0.55, 1.00),  # a pale glow
        _rgb(hue - 0.05, 0.95, 0.30),    # depth
    ]


# Two hues each, strong and apart enough to be told at a glance; a cover
# takes one by number (the caller counts on) or by its name.
PALETTES = [
    (0.98, 0.07), (0.06, 0.93), (0.92, 0.78), (0.76, 0.62), (0.61, 0.50), (0.47, 0.36),
    (0.36, 0.52), (0.10, 0.99), (0.69, 0.88), (0.53, 0.74), (0.88, 0.05), (0.60, 0.40),
]


def pick(key):
    """A palette for a number (taken round the list) or a name."""
    if isinstance(key, int):
        return PALETTES[key % len(PALETTES)]
    return PALETTES[int(hashlib.sha256(str(key).encode()).hexdigest()[:8], 16) % len(PALETTES)]


def _smooth(edge0, edge1, x):
    t = np.clip((x - edge0) / (edge1 - edge0), 0, 1)
    return t * t * (3 - 2 * t)


def ground(colours, seed, side=SIDE, shape=None):
    """A field of soft lights: each colour a wide bell, mixed by weight.
    `shape` "rings" lays Rotation's figure into it: a record's grooves seen
    from a corner."""
    rnd = np.random.default_rng(int(hashlib.sha256(str(seed).encode()).hexdigest()[:12], 16))
    y, x = np.mgrid[0:side, 0:side].astype(np.float32) / side
    turn = rnd.uniform(0, 2 * math.pi)
    spots = [  # where the lights stand before the cover's own turn, and how wide
        (0.50, 0.50, 0.90, 0.55),
        (0.16, 0.20, 0.42, 1.00),
        (0.90, 0.30, 0.40, 0.95),
        (0.62, 1.02, 0.36, 0.90),
        (0.02, 0.96, 0.40, 0.90),
    ]
    total = np.zeros((side, side), np.float32)
    mix = np.zeros((side, side, 3), np.float32)
    for (cx, cy, width, weight), colour in zip(spots, colours):
        if width < 0.9:
            dx, dy = cx - 0.5, cy - 0.5
            cx = 0.5 + dx * math.cos(turn) - dy * math.sin(turn) + rnd.uniform(-0.06, 0.06)
            cy = 0.5 + dx * math.sin(turn) + dy * math.cos(turn) + rnd.uniform(-0.06, 0.06)
            width *= rnd.uniform(0.9, 1.15)
        # stretched a little along a slant: lights that flow, not dots
        slant = rnd.uniform(0, math.pi)
        u = (x - cx) * math.cos(slant) + (y - cy) * math.sin(slant)
        v = -(x - cx) * math.sin(slant) + (y - cy) * math.cos(slant)
        w = weight * np.exp(-(u * u / (2 * (width * 1.25) ** 2) + v * v / (2 * (width * 0.8) ** 2)))
        total += w
        mix += w[..., None] * colour.astype(np.float32)
    field = mix / total[..., None]
    lum = float((field @ np.array([0.2126, 0.7152, 0.0722], np.float32)).mean())
    if lum > 0.42:                       # white letters have to stand on it
        field *= 0.42 / lum
    if shape == "rings":
        # a record seen from a corner: bands, each lit from its inner edge
        cx, cy = rnd.choice([(1.08, 1.10), (1.10, 0.52), (0.50, 1.22)])
        r = np.hypot(x - cx, y - cy)
        band = r / 0.105
        inside = band - np.floor(band)
        shade = (0.5 - inside) * 0.34 * (0.55 + 0.45 * np.cos(np.arctan2(y - cy, x - cx) * 2 + turn))
        edge = 1 - _smooth(0.0, 0.035, np.minimum(inside, 1 - inside))
        field = field * (1 + shade[..., None]) + (edge * 0.045)[..., None]
    field += rnd.normal(0, 0.006, (side, side, 1)).astype(np.float32)   # grain against banding
    return Image.fromarray((np.clip(field, 0, 1) * 255).astype(np.uint8), "RGB")


# --------------------------------------------------------------- letters

def font(size, weight=600):
    f = ImageFont.truetype(FONT, int(round(size)))
    axes = [a["name"] if isinstance(a["name"], str) else a["name"].decode() for a in f.get_variation_axes()]
    values = []
    for a, spec in zip(axes, f.get_variation_axes()):
        if "eight" in a:
            values.append(weight)
        else:                                 # optical size: the display cut
            values.append(spec["maximum"])
    f.set_variation_by_axes(values)
    return f


def text_width(text, f, tracking=0.0):
    return sum(f.getlength(c) for c in text) + tracking * f.size * max(len(text) - 1, 0)


def put(draw, text, x, baseline, f, tracking=0.0, fill=(255, 255, 255, 255), ink=False):
    """Text standing on `baseline`, from x; `ink` begins at the first
    letter's ink instead of its side bearing."""
    if ink and text:
        x -= f.getbbox(text[0])[0]
    for c in text:
        draw.text((x, baseline), c, font=f, fill=fill, anchor="ls")
        x += f.getlength(c) + tracking * f.size
    return x


def wrap(text, f, room, tracking=0.0):
    lines, line = [], ""
    for word in text.split():
        trial = (line + " " + word).strip()
        if line and text_width(trial, f, tracking) > room:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + [line] if line else lines


# ----------------------------------------------------------------- marks

def mark_rotation(height):
    """Rotation's record (static/mark.svg): three rings, the label, the hole."""
    k = 4
    side = int(round(height * k))
    s = side / 50.0                      # the rings span 2 x (24 + 0.8) of the 64
    c = side / 2
    img = Image.new("L", (side, side), 0)
    d = ImageDraw.Draw(img)
    for r, alpha in ((24, 0.45), (18, 0.6), (12, 0.8)):
        w = max(int(round(2.6 * s)), 1)
        d.ellipse([c - r * s - w / 2, c - r * s - w / 2, c + r * s + w / 2, c + r * s + w / 2], outline=int(255 * alpha), width=w)
    d.ellipse([c - 7 * s, c - 7 * s, c + 7 * s, c + 7 * s], fill=255)
    d.ellipse([c - 2.2 * s, c - 2.2 * s, c + 2.2 * s, c + 2.2 * s], fill=0)
    return img.resize((int(round(height)), int(round(height))), Image.LANCZOS)


def brand(img, side=SIDE):
    """The mark and the name, top right - where a playlist's maker stands."""
    name = "Rotation"
    f = font(side * 0.052, 700)
    cap = side * 0.052 * 0.727                      # Inter's capitals
    height = cap * 1.5
    mark = mark_rotation(height)
    gap = side * 0.012
    width = mark.width + gap + text_width(name, f, -0.02)
    right, top = side * (1 - 0.043), side * 0.036
    baseline = top + cap * 1.55
    x = right - width
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    white = Image.new("RGBA", mark.size, (255, 255, 255, 255))
    drop = cap * 1.25                               # the mark's top above the baseline
    layer.paste(white, (int(round(x)), int(round(baseline - drop))), mark)
    put(ImageDraw.Draw(layer), name, x + mark.width + gap, baseline, f, -0.02)
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


# ---------------------------------------------------------------- covers

def numbered(line, digits, colours, note=None, seed=None, shape="rings", side=SIDE):
    """A line and a large number under it - Rotation's charts ("Top" over
    "25") and years ("Top-Songs" over "26"). `note` stands small at the top
    left: the span a chart covers."""
    hue, second = pick(colours)
    img = ground(palette(hue, second), seed or (line + digits + str(note)), side, shape).convert("RGBA")
    d = ImageDraw.Draw(img)
    left = side * 0.047
    big = font(side * (0.56 if len(digits) < 3 else 0.46), 500)
    put(d, digits, left, side * 0.94, big, -0.045, ink=True)
    put(d, line, left, side * (0.415 if len(digits) < 3 else 0.50), font(side * 0.129, 500), -0.02, ink=True)
    if note:
        put(d, note.upper(), left, side * 0.092, font(side * 0.048, 650), 0.04, fill=(255, 255, 255, 225), ink=True)
    return brand(img.convert("RGB"), side)


# One pair of colours for each span a chart can cover, so the three or four
# lists of one listener are told apart at a glance.
PERIOD_COLOURS = {"7d": 1, "30d": 3, "90d": 4, "year": 5, "all": 0}


def plain(period, side=SIDE):
    """A chart's ground without a word on it, for a client that shows the
    cover as a page's backdrop, where the lettering would be cut."""
    hue, second = pick(PERIOD_COLOURS.get(period, 2))
    return ground(palette(hue, second), "chart-%s" % period, side, "rings")


def chart(size, period, label, side=SIDE):
    """A kept chart: "Top" over its size, the span (`label`, in the
    playlist's language: "7 Tage", "All time") top left."""
    return numbered("Top", str(size), PERIOD_COLOURS.get(period, 2), note=label,
                    seed="chart-%s" % period, side=side)


def year(year, lang="en", side=SIDE):
    """A year's keepsake: "Top Songs" over the year's two digits, each year
    in colours of its own."""
    line = "Top-Songs" if lang == "de" else "Top Songs"
    return numbered(line, "%02d" % (int(year) % 100), int(year) * 5 + 2, note=str(year),
                    seed="year-%s" % year, side=side)


def jpeg(image):
    import io
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90)
    return out.getvalue()
