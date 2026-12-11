"""Premium Tamil matrimony card renderer.

Produces a 1240 x 1754 px card (A4 portrait at 150 dpi) that follows the
reference invitation design: cream paper, gold ornamental border with floral
corner sprays, a lotus crest, a large Tamil heading, an arched portrait frame
on the left, Tamil profile rows on the right and a maroon contact number
footer with a phone icon.

All text is drawn through tamil_text (Windows GDI) so Tamil is shaped
correctly, then composited onto the Pillow canvas.
"""

from __future__ import annotations

import math
import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

import tamil_text as tt

CARD_W, CARD_H = 1240, 1754

CREAM = (253, 247, 234)
CREAM_MID = (247, 236, 214)
CREAM_DARK = (238, 223, 193)
GOLD = (196, 156, 74)
GOLD_LIGHT = (231, 203, 135)
GOLD_PALE = (248, 233, 194)
GOLD_DARK = (146, 107, 38)
MAROON = (112, 24, 34)
MAROON_DEEP = (84, 16, 24)
VALUE_INK = (70, 18, 28)
BODY_INK = (58, 42, 32)
SOFT_INK = (110, 86, 64)

TAMIL_FONT = "Vijaya"
LATIN_SERIF = "Georgia"

HEADING = "வரன் விவரம்"
SUBTITLE = "MATRIMONY PROFILE"

# key, Tamil label, value style
FIELDS = [
    ("name", "வரன் பெயர்", "name"),
    ("date", "பிறந்த தேதி", "bold"),
    ("star", "நட்சத்திரம்", "bold"),
    ("rasi", "ராசி", "bold"),
    ("height", "உயரம்", "plain"),
    ("education", "கல்வி", "plain"),
    ("job", "வேலை", "plain"),
    ("address", "முகவரி", "plain"),
]
OPTIONAL_KEYS = ("height", "education", "job", "rasi")


# --------------------------------------------------------------------------- #
# geometry helpers (every box is normalised so Pillow never sees x1 < x0)
# --------------------------------------------------------------------------- #
def _box(x0, y0, x1, y1):
    x0, y0, x1, y1 = (int(round(v)) for v in (x0, y0, x1, y1))
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    return [x0, y0, x1, y1]


def _rounded(img, box, radius, fill=None, outline=None, width=1):
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = _box(*box)
    radius = max(0, min(int(radius), (x1 - x0) // 2, (y1 - y0) // 2))
    d.rounded_rectangle(
        [x0, y0, x1, y1], radius=radius, fill=fill, outline=outline, width=max(1, int(width))
    )


def _gradient(size, top, bottom, horizontal=False):
    w, h = max(1, int(size[0])), max(1, int(size[1]))
    if horizontal:
        line = Image.new("RGB", (w, 1))
        px = line.load()
        for x in range(w):
            t = x / max(1, w - 1)
            px[x, 0] = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    else:
        line = Image.new("RGB", (1, h))
        px = line.load()
        for y in range(h):
            t = y / max(1, h - 1)
            px[0, y] = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    return line.resize((w, h), Image.BILINEAR)


def _bezier(p0, p1, p2, p3, steps=28):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        u = 1 - t
        pts.append(
            (
                u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0],
                u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1],
            )
        )
    return pts


def _leaf(draw, base, tip, bulge, fill, outline=None, width=1):
    bx, by = base
    tx, ty = tip
    dx, dy = tx - bx, ty - by
    ln = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / ln, dx / ln
    mx, my = (bx + tx) / 2, (by + ty) / 2
    left = _bezier(base, (mx + nx * bulge, my + ny * bulge), (mx + nx * bulge * 0.55, my + ny * bulge * 0.55), tip)
    right = _bezier(tip, (mx - nx * bulge * 0.55, my - ny * bulge * 0.55), (mx - nx * bulge, my - ny * bulge), base)
    poly = left + right
    if len(poly) >= 3:
        draw.polygon(poly, fill=fill)
        if outline:
            draw.line(poly + [poly[0]], fill=outline, width=max(1, int(width)), joint="curve")


def _stroke(draw, pts, w0, w1, color):
    """Tapering brush stroke: the polyline is resampled so the dots overlap."""
    dense = []
    for i in range(len(pts) - 1):
        (x0, y0), (x1, y1) = pts[i], pts[i + 1]
        n = max(1, int(math.hypot(x1 - x0, y1 - y0) / 0.7))
        for k in range(n):
            t = k / n
            dense.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
    dense.append(pts[-1])
    total = max(1, len(dense) - 1)
    for i, (x, y) in enumerate(dense):
        t = i / total
        r = max(0.7, w0 + (w1 - w0) * t)
        draw.ellipse(_box(x - r, y - r, x + r, y + r), fill=color)


def _spiral(cx, cy, r0, r1, turns, start=0.0, steps=72):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        a = start + t * turns * 2 * math.pi
        r = r0 + (r1 - r0) * t
        pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    return pts


def _wrap_lines(text, size_px, bold, max_width):
    """Wrap text to a pixel width; hard-splits words that are too long."""
    words = str(text or "").split()
    if not words:
        return []
    lines, cur = [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if tt.text_size(trial, size_px, bold=bold)[0] <= max_width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        while tt.text_size(word, size_px, bold=bold)[0] > max_width and len(word) > 1:
            lo, hi = 1, len(word)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if tt.text_size(word[:mid], size_px, bold=bold)[0] <= max_width:
                    lo = mid
                else:
                    hi = mid - 1
            lines.append(word[:lo])
            word = word[lo:]
        cur = word
    if cur:
        lines.append(cur)
    return lines


def _block(text, size_px, color, bold=False, max_width=None, leading=0.14, max_lines=None):
    """Render wrapped text as one RGBA image with controlled line spacing."""
    text = str(text or "").strip()
    if not text:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    lines = _wrap_lines(text, size_px, bold, max_width) if max_width else text.split("\n")
    if not lines:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and tt.text_size(last + "\u2026", size_px, bold=bold)[0] > (max_width or 10 ** 6):
            last = last[:-1].rstrip()
        lines[-1] = (last + "\u2026") if last else "\u2026"

    imgs = [tt.render_text(line, size_px, color, bold=bold) for line in lines]
    gap = max(2, int(size_px * leading))
    width = max(i.width for i in imgs)
    height = sum(i.height for i in imgs) + gap * (len(imgs) - 1)
    out = Image.new("RGBA", (max(1, width), max(1, height)), (0, 0, 0, 0))
    y = 0
    for im in imgs:
        out.alpha_composite(im, (0, y))
        y += im.height + gap
    return out


def _flower(size, petals=6, angle=0.0, body=GOLD_LIGHT, edge=GOLD, core=MAROON, ss=4):
    s = max(8, int(size * ss))
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = cy = s / 2
    r = s * 0.44
    for k in range(petals):
        a = angle + k * 2 * math.pi / petals
        tip = (cx + math.cos(a) * r, cy + math.sin(a) * r)
        base = (cx + math.cos(a) * r * 0.10, cy + math.sin(a) * r * 0.10)
        _leaf(d, base, tip, r * 0.34, body, edge, max(1, ss))
    d.ellipse(_box(cx - r * 0.20, cy - r * 0.20, cx + r * 0.20, cy + r * 0.20), fill=core)
    d.ellipse(_box(cx - r * 0.09, cy - r * 0.09, cx + r * 0.09, cy + r * 0.09), fill=GOLD_PALE)
    return img.resize((int(size), int(size)), Image.LANCZOS)


def _lotus(size, ss=4):
    """Solid gold lotus with a warm glow, as on the reference card."""
    s = int(size * ss)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, base_y = s / 2, s * 0.78

    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse(_box(cx - s * 0.34, base_y - s * 0.54, cx + s * 0.34, base_y + s * 0.16),
               fill=(255, 230, 170, 90))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(s * 0.07)))

    # outer petals
    for ang, frac, bulge in ((-58, 0.60, 0.36), (0, 0.80, 0.30), (58, 0.60, 0.36)):
        a = math.radians(ang)
        ln = s * 0.62 * frac
        tip = (cx + math.sin(a) * ln, base_y - math.cos(a) * ln)
        _leaf(d, (cx, base_y), tip, ln * bulge, GOLD + (255,), GOLD_DARK + (255,), 1.8 * ss)

    # inner petals
    for ang, frac in ((-30, 0.54), (30, 0.54)):
        a = math.radians(ang)
        ln = s * 0.62 * frac
        tip = (cx + math.sin(a) * ln, base_y - math.cos(a) * ln)
        _leaf(d, (cx, base_y - s * 0.01), tip, ln * 0.26,
              GOLD_LIGHT + (255,), GOLD_DARK + (255,), 1.6 * ss)

    # bowl base
    d.chord(_box(cx - s * 0.24, base_y - s * 0.10, cx + s * 0.24, base_y + s * 0.20),
            0, 180, fill=GOLD_DARK + (255,))
    d.chord(_box(cx - s * 0.19, base_y - s * 0.09, cx + s * 0.19, base_y + s * 0.15),
            0, 180, fill=GOLD + (255,))

    # core
    d.ellipse(_box(cx - s * 0.045, base_y - s * 0.09, cx + s * 0.045, base_y),
              fill=MAROON + (255,))
    return img.resize((int(size), int(size)), Image.LANCZOS)


def _corner_motif(size, ss=3):
    """Rich floral corner spray for the top-left corner; rotated for the others."""
    s = int(size * ss)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    gold, dark = GOLD + (228,), GOLD_DARK + (205,)
    clear = (0, 0, 0, 0)

    # main S-stem sweeping across the corner
    stem = _bezier((s * 0.05, s * 0.54), (s * 0.15, s * 0.30),
                   (s * 0.30, s * 0.15), (s * 0.54, s * 0.05), steps=44)
    _stroke(d, stem, 1.9 * ss, 1.1 * ss, gold)

    # spirals at both ends of the stem
    _stroke(d, _spiral(s * 0.05, s * 0.54, s * 0.010, s * 0.052, 1.7, start=math.pi * 0.5),
            1.4 * ss, 0.5 * ss, gold)
    _stroke(d, _spiral(s * 0.54, s * 0.05, s * 0.010, s * 0.052, 1.7, start=math.pi * 1.5),
            1.4 * ss, 0.5 * ss, gold)

    # leaf clusters branching off the stem
    for t, side in ((0.26, 1), (0.50, -1), (0.74, 1)):
        i = int(t * (len(stem) - 1))
        px, py = stem[i]
        qx, qy = stem[min(i + 3, len(stem) - 1)]
        base = math.atan2(qy - py, qx - px) + side * math.radians(90)
        for spread, ln in ((-0.55, 0.090), (0.0, 0.130), (0.55, 0.090)):
            a = base + spread
            tip = (px + math.cos(a) * s * ln, py + math.sin(a) * s * ln)
            _leaf(d, (px, py), tip, s * ln * 0.34, clear, gold, 1.1 * ss)
        d.ellipse(_box(px - 2 * ss, py - 2 * ss, px + 2 * ss, py + 2 * ss), fill=dark)

    # small flower near the corner
    fl = _flower(s * 0.22, petals=5, angle=0.3, body=clear, edge=GOLD, core=GOLD_DARK)
    img.alpha_composite(fl, (int(s * 0.18 - fl.width / 2), int(s * 0.18 - fl.height / 2)))

    # inner stem, parallel to the main one, with curls at both ends
    inner = _bezier((s * 0.12, s * 0.74), (s * 0.22, s * 0.40),
                    (s * 0.40, s * 0.22), (s * 0.74, s * 0.12), steps=48)
    _stroke(d, inner, 1.4 * ss, 0.8 * ss, gold)
    _stroke(d, _spiral(s * 0.12, s * 0.74, s * 0.008, s * 0.040, 1.5, start=math.pi * 0.5),
            1.1 * ss, 0.4 * ss, gold)
    _stroke(d, _spiral(s * 0.74, s * 0.12, s * 0.008, s * 0.040, 1.5, start=math.pi * 1.5),
            1.1 * ss, 0.4 * ss, gold)

    # berry dots along the diagonal
    for t in (0.34, 0.42, 0.50):
        px = py = s * t
        d.ellipse(_box(px - 2.4 * ss, py - 2.4 * ss, px + 2.4 * ss, py + 2.4 * ss), fill=gold)

    return img.resize((int(size), int(size)), Image.LANCZOS)


def _arch_mask(size, radius, ss=2):
    """Arch mask, supersampled so the curve has no stair steps."""
    w, h = max(1, int(size[0])), max(1, int(size[1]))
    radius = int(max(1, min(radius, w // 2, h)))
    mask = Image.new("L", (w * ss, h * ss), 0)
    d = ImageDraw.Draw(mask)
    r = radius * ss
    d.rectangle(_box(0, r - ss, w * ss - 1, h * ss - 1), fill=255)
    d.ellipse(_box(0, 0, w * ss - 1, r * 2 - ss), fill=255)
    return mask.resize((w, h), Image.LANCZOS)


def _arch_ring(size, radius, inset, thickness):
    w, h = size
    outer = Image.new("L", (w, h), 0)
    outer.paste(
        _arch_mask((max(1, w - 2 * inset), max(1, h - 2 * inset)), max(1, radius - inset)),
        (inset, inset),
    )
    inner = Image.new("L", (w, h), 0)
    t = max(1, thickness)
    inner.paste(
        _arch_mask((max(1, w - 2 * (inset + t)), max(1, h - 2 * (inset + t))), max(1, radius - inset - t)),
        (inset + t, inset + t),
    )
    return ImageChops.subtract(outer, inner)


def _shadow(layer, blur, color=(86, 58, 26), strength=110):
    alpha = layer.getchannel("A").filter(ImageFilter.GaussianBlur(blur))
    if strength < 255:
        alpha = alpha.point(lambda v: v * strength // 255)
    sh = Image.new("RGBA", layer.size, color + (0,))
    sh.putalpha(alpha)
    return sh


def _phone_glyph(size, color):
    """Curved handset icon."""
    ss = 4
    s = int(size * ss)
    side = int(s * 1.6)
    img = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = cy = side / 2
    ring = s * 0.19
    band = s * 0.13
    d.arc(
        _box(cx - ring - band / 2, cy - ring - band / 2, cx + ring + band / 2, cy + ring + band / 2),
        197,
        343,
        fill=color + (255,),
        width=max(2, int(band)),
    )
    for ang in (197, 343):
        ax = cx + math.cos(math.radians(ang)) * ring
        ay = cy + math.sin(math.radians(ang)) * ring
        rr = band * 0.62
        d.ellipse(_box(ax - rr, ay - rr, ax + rr, ay + rr), fill=color + (255,))
    img = img.rotate(-38, resample=Image.BICUBIC, expand=False)
    ink = img.getchannel("A").getbbox()
    if not ink:
        return Image.new("RGBA", (int(size), int(size)), (0, 0, 0, 0))
    handset = img.crop(ink)
    scale = min(size / handset.width, size / handset.height)
    return handset.resize(
        (max(1, int(handset.width * scale)), max(1, int(handset.height * scale))), Image.LANCZOS
    )


# --------------------------------------------------------------------------- #
# paper, frame, header
# --------------------------------------------------------------------------- #
def _paper(size):
    w, h = size
    img = _gradient((w, h), (254, 250, 240), (244, 231, 205)).convert("RGBA")
    noise = Image.effect_noise((w, h), 10)
    alpha = noise.point(lambda v: max(0, (v - 120) // 7))
    grain = Image.new("RGBA", (w, h), (122, 94, 56, 0))
    grain.putalpha(alpha)
    img.alpha_composite(grain)

    vig = Image.new("L", (w, h), 0)
    vd = ImageDraw.Draw(vig)
    vd.rectangle(_box(0, 0, w, h), fill=30)
    vd.rectangle(_box(70, 70, w - 70, h - 70), fill=0)
    vig = vig.filter(ImageFilter.GaussianBlur(120))
    shade = Image.new("RGBA", (w, h), (124, 86, 42, 0))
    shade.putalpha(vig)
    img.alpha_composite(shade)
    return img


def _frame(img):
    w, h = img.size
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    _rounded(layer, (38, 38, w - 38, h - 38), 16, outline=GOLD + (255,), width=2)
    _rounded(layer, (47, 47, w - 47, h - 47), 13, outline=GOLD_DARK + (120,), width=1)

    img.alpha_composite(layer)

    # floral sprays on all four corners
    motif = _corner_motif(250)
    pad = 46
    x_right, y_bottom = w - pad - motif.width, h - pad - motif.height
    for rot, pos in (
        (None, (pad, pad)),
        (Image.ROTATE_270, (x_right, pad)),
        (Image.ROTATE_180, (x_right, y_bottom)),
        (Image.ROTATE_90, (pad, y_bottom)),
    ):
        piece = motif if rot is None else motif.transpose(rot)
        img.alpha_composite(piece, (int(pos[0]), int(pos[1])))


def _divider(layer, cx, y, half=176, alpha=205):
    """Gold rule with symmetric curls, leaves and a maroon centre diamond."""
    d = ImageDraw.Draw(layer)
    gold, dark = GOLD + (alpha,), GOLD_DARK + (alpha,)
    for direction in (-1, 1):
        d.line([cx + direction * 26, y, cx + direction * half, y], fill=gold, width=1)
        pts = _bezier((cx + direction * 30, y), (cx + direction * 74, y - 19),
                      (cx + direction * 104, y + 13), (cx + direction * 132, y - 2))
        _stroke(d, pts, 2.0, 0.6, gold)
        _leaf(d, (cx + direction * 78, y - 14), (cx + direction * 98, y - 31), 8,
              GOLD_PALE + (255,), gold, 1)
        _leaf(d, (cx + direction * 104, y + 8), (cx + direction * 122, y + 24), 7,
              GOLD_PALE + (255,), gold, 1)
        d.ellipse(_box(cx + direction * half - 3, y - 3, cx + direction * half + 3, y + 3), fill=dark)
    d.polygon([(cx - 6, y), (cx, y - 7), (cx + 6, y), (cx, y + 7)], fill=MAROON + (255,))
    d.ellipse(_box(cx - 2, y - 2, cx + 2, y + 2), fill=GOLD_PALE + (255,))


def _header(img):
    w = img.size[0]
    cx = w // 2
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    lotus = _lotus(122)
    layer.alpha_composite(lotus, (cx - lotus.width // 2, 54))

    # flourishes either side of the lotus
    for direction in (-1, 1):
        pts = _bezier((cx + direction * 54, 132), (cx + direction * 96, 128),
                      (cx + direction * 128, 118), (cx + direction * 168, 104))
        _stroke(d, pts, 1.6, 0.6, GOLD + (215,))
        for t, up in ((0.35, 1), (0.68, -1)):
            i = int(t * (len(pts) - 1))
            px, py = pts[i]
            _leaf(d, (px, py), (px + direction * 20, py - up * 16), 6,
                  GOLD_PALE + (255,), GOLD + (220,), 1)
        d.ellipse(_box(cx + direction * 172 - 3, 101, cx + direction * 172 + 3, 107),
                  fill=GOLD_DARK + (200,))

    heading = tt.render_text(HEADING, 126, MAROON_DEEP, bold=True)
    hx, hy = int(cx - heading.width / 2), 186
    layer.alpha_composite(heading, (hx, hy))

    tt.draw_tracked_text(layer, (cx, hy + heading.height + 40), SUBTITLE, 30,
                         GOLD_DARK, 10, bold=True, family=LATIN_SERIF, anchor="ma")

    _divider(layer, cx, hy + heading.height + 96, half=176)
    img.alpha_composite(layer)


# --------------------------------------------------------------------------- #
# portrait + information
# --------------------------------------------------------------------------- #
def _flower_watermark(size):
    w, h = size
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    mark = _flower(320, petals=14, body=(206, 182, 138, 255),
                   edge=(198, 172, 124, 255), core=(206, 182, 138, 255))
    mark.putalpha(mark.getchannel("A").point(lambda v: v * 40 // 255))
    out.alpha_composite(mark, (int((w - mark.width) / 2), int(h * 0.34)))
    ring = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ring)
    cy = h * 0.34 + mark.height * 0.5
    d.arc(_box(w / 2 - 176, cy - 176, w / 2 + 176, cy + 176), 0, 360,
          fill=(200, 172, 122, 80), width=1)
    for k in range(24):
        a = math.radians(15 * k)
        px, py = w / 2 + math.cos(a) * 196, cy + math.sin(a) * 196
        d.ellipse(_box(px - 2, py - 2, px + 2, py + 2), fill=(198, 168, 116, 80))
    out.alpha_composite(ring)
    return out


def _arch_portrait(img, photo):
    ax0, ay0, ax1, ay1 = 100, 520, 660, 1300
    w, h = ax1 - ax0, ay1 - ay0
    radius = w // 2
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    art = _gradient((w, h), (248, 236, 213), (232, 213, 178)).convert("RGBA")
    photo_img = None
    if isinstance(photo, Image.Image):
        try:
            photo_img = photo.convert("RGB")
        except Exception:
            photo_img = None
    elif photo and os.path.exists(str(photo)):
        try:
            photo_img = ImageOps.exif_transpose(Image.open(photo)).convert("RGB")
        except Exception:
            photo_img = None

    if photo_img is not None:
        art = ImageOps.fit(photo_img, (w, h), Image.LANCZOS, centering=(0.5, 0.32)).convert("RGBA")

    if photo_img is None:
        art.alpha_composite(_flower_watermark((w, h)))
        hint = tt.render_text("உங்கள் படம்", 40, (164, 134, 90))
        layer.alpha_composite(hint, (int((w - hint.width) / 2), int(h - 118)))

    # concentric arch rings: gold, cream, hairline, cream
    for inset, thickness, color, alpha in (
        (0, 11, GOLD, 255),
        (11, 5, CREAM, 255),
        (16, 2, GOLD_DARK, 210),
        (18, 5, CREAM, 255),
    ):
        ring = Image.new("RGBA", (w, h), color + (0,))
        mask = _arch_ring((w, h), radius, inset, thickness)
        if alpha < 255:
            mask = mask.point(lambda v: v * alpha // 255)
        ring.putalpha(mask)
        layer.alpha_composite(ring)

    pad = 23
    pw, ph = w - pad * 2, h - pad * 2
    art = art.crop(_box(pad, pad, pad + pw, pad + ph))
    art.putalpha(ImageChops.multiply(art.getchannel("A"), _arch_mask((pw, ph), radius - pad)))
    layer.alpha_composite(art, (pad, pad))

    img.alpha_composite(_shadow(layer, 14, (84, 56, 24), 105), (ax0 + 5, ay0 + 9))
    img.alpha_composite(layer, (ax0, ay0))


def _rows(data, label_size, value_size, small_size, value_width, keep, addr_lines=6):
    rows = []
    for key, label, style in FIELDS:
        if key not in keep:
            continue
        value = (data.get(key) or "").strip()
        if not value:
            continue
        label_img = tt.render_text(label + ":", label_size, MAROON, bold=True)
        vsize = value_size + (8 if style == "name" else 0)
        color = VALUE_INK if style in ("name", "bold") else BODY_INK
        value_img = _block(
            value,
            vsize,
            color,
            bold=style != "plain",
            max_width=value_width,
            max_lines=addr_lines if key == "address" else None,
        )
        sub = None
        if key == "date":
            t = (data.get("time") or "").strip()
            if t:
                sub = tt.render_text(f"(நேரம்: {t})", small_size, SOFT_INK)
        rows.append((label_img, value_img, sub))
    return rows


def _rows_height(rows, gap, inner_gap):
    total = 0
    for label_img, value_img, sub in rows:
        total += label_img.height + inner_gap + value_img.height
        if sub:
            total += inner_gap + sub.height
    return total + gap * max(0, len(rows) - 1)


def _info_panel(img, data):
    """Draw the profile rows and return the bottom edge of the block."""
    x0, x1 = 700, 1170
    top, arch_bottom = 548, 1300
    footer_min, footer_max = 1400, 1560
    indent = 38
    value_w = x1 - (x0 + indent)
    inner = 6

    keep = [k for k, _, _ in FIELDS if (data.get(k) or "").strip()]
    if not keep:
        return footer_min

    # 1. keep the design size, 2. shrink a little, 3. drop optional rows,
    # 4. trim the address. Text is never shrunk below 80%.
    scale, addr_lines = 1.0, 6
    while True:
        rows = _rows(data, int(33 * scale), int(40 * scale), int(25 * scale),
                     value_w, keep, addr_lines)
        content = _rows_height(rows, 0, inner)
        if content <= footer_min - 70 - top:
            break
        if scale > 0.80:
            scale = max(0.80, scale - 0.04)
            continue
        drop = next((k for k in OPTIONAL_KEYS if k in keep), None)
        if drop:
            keep.remove(drop)
            continue
        if addr_lines > 2:
            addr_lines -= 1
            continue
        break

    n = len(rows)
    content = _rows_height(rows, 0, inner)
    avail = footer_min - 70 - top
    if content > avail:
        avail = footer_max - 70 - top
    gap = 0 if n < 2 else max(16, min(56, int((avail - content) / (n - 1))))
    block_h = content + gap * (n - 1)

    # short blocks sit a little lower so they balance the tall portrait
    y = top + min(110, max(0, (arch_bottom - top - block_h) // 3))

    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    for label_img, value_img, sub in rows:
        bullet = _flower(30, petals=4, angle=0.2, core=GOLD_DARK)
        layer.alpha_composite(
            bullet, (x0 - bullet.width // 2, y + (label_img.height - bullet.height) // 2)
        )
        layer.alpha_composite(label_img, (x0 + 18, y))
        vy = y + label_img.height + inner
        layer.alpha_composite(value_img, (x0 + indent, vy))
        vy += value_img.height
        if sub:
            vy += 4
            layer.alpha_composite(sub, (x0 + indent + 4, vy))
            vy += sub.height
        y = vy + gap

    img.alpha_composite(layer)
    return y - gap


def _footer(img, phone, block_bottom=0):
    w = img.size[0]
    cx = w // 2
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    # the rule follows the text block, inside safe limits
    rule_y = max(1400, min(1560, int(block_bottom) + 64))
    _divider(layer, cx, rule_y, half=300, alpha=190)

    phone = (phone or "").strip()
    if not phone:
        img.alpha_composite(layer)
        return
    number = tt.render_text(phone, 58, MAROON_DEEP, bold=True, family=LATIN_SERIF)
    plate = 82
    gap = 26
    total = plate + gap + number.width
    start = int(cx - total / 2)
    cy = min(rule_y + 96, 1648)

    d.ellipse(_box(start, cy - plate / 2, start + plate, cy + plate / 2), fill=GOLD_PALE + (255,))
    d.ellipse(_box(start + 3, cy - plate / 2 + 3, start + plate - 3, cy + plate / 2 - 3),
              outline=GOLD + (255,), width=2)
    glyph = _phone_glyph(44, MAROON_DEEP)
    layer.alpha_composite(glyph, (int(start + (plate - glyph.width) / 2),
                                  int(cy - glyph.height / 2)))
    layer.alpha_composite(number, (start + plate + gap, int(cy - number.height / 2)))

    img.alpha_composite(layer)


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #
def render_card(data: dict | None = None, photo=None) -> Image.Image:
    """Render the full card. photo may be a path or a PIL image."""
    data = data or {}
    img = _paper((CARD_W, CARD_H))
    _frame(img)
    _header(img)
    _arch_portrait(img, photo)
    bottom = _info_panel(img, data)
    _footer(img, data.get("phone", ""), bottom)
    return img.convert("RGB")


def sample_data() -> dict:
    return {
        "name": "வ. நித்யா",
        "date": "2.2.1997",
        "time": "3.40pm",
        "star": "அனுஷம்",
        "rasi": "விருச்சிகம்",
        "height": "5 அடி 4 அங்குலம்",
        "education": "கணினி அறிவியல் பட்டதாரி",
        "job": "மென்பொருள் பொறியாளர்",
        "address": "24, பத்திநாதர் தெரு, மாயனூர்,\nK.R.புரம், சென்னை",
        "phone": "9994855768",
    }
