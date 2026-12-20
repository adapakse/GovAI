# -*- coding: utf-8 -*-
"""Generuje rastrowe wersje logo GOVai (PNG/ICO) z geometrii zdefiniowanej w SVG (tarcza + siatka 2×2).

Uruchomienie (Windows, bez lokalnego Pythona) — kontener z fontami systemowymi:
  docker run --rm -v C:/dev/govai:/src -v C:/Windows/Fonts:/fonts:ro python:3.12-slim \
    sh -c "pip install -q pillow && python /src/branding/build_raster.py"
"""

import os
from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(__file__), "raster")
os.makedirs(OUT, exist_ok=True)

NAVY  = (27, 53, 94, 255)      # #1B355E — tarcza, wordmark GOV
BLUE  = (30, 111, 191, 255)    # #1E6FBF — pole wyróżnione, „ai” (jasne tło)
BLUE_ON_DARK = (91, 164, 240, 255)  # #5BA4F0 — pole wyróżnione, „ai” (ciemne tło)
WHITE = (255, 255, 255, 255)
CLEAR = (0, 0, 0, 0)

SS = 4  # supersampling — krzywe tarczy rysujemy łamaną i zmniejszamy filtrem Lanczosa

for _d in ("/fonts", "C:/Windows/Fonts"):
    if os.path.isdir(_d):
        FONT_DIR = _d
        break
else:
    raise SystemExit("Brak katalogu z fontami (oczekiwano /fonts albo C:/Windows/Fonts)")
FONT_BOLD = os.path.join(FONT_DIR, "segoeuib.ttf")
FONT_REG = os.path.join(FONT_DIR, "segoeui.ttf")


def _cubic(p0, p1, p2, p3, n=48):
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        x = u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _shield_outline(k, geom):
    """Łamana po konturze tarczy (viewBox 100) przeskalowana o k; geom = (top, side_y, bottom, x_in)."""
    top, sy, bottom, xi = geom
    xo = 100 - xi
    pts = [(50, top), (xo, sy), (xo, 52)]
    pts += _cubic((xo, 52), (xo, 72), (70, 86 - (94 - bottom)), (50, bottom))[1:]
    pts += _cubic((50, bottom), (30, 86 - (94 - bottom)), (xi, 72), (xi, 52))[1:]
    pts += [(xi, sy), (50, top)]
    return [(x * k, y * k) for x, y in pts]


def _stroke_polygons(pts, half):
    """Obrys zamkniętej, wypukłej łamanej o grubości 2*half jako para wielokątów: zewnętrzny (zaokrąglone
    złącza, jak stroke-linejoin=round) i wewnętrzny (złącza ostre). Pillow nie ma obrysu ścieżek, a gruba
    łamana (ImageDraw.line) zostawia artefakty na krzywiznach."""
    import math
    pts = pts[:-1] if pts[0] == pts[-1] else pts
    n = len(pts)
    # orientacja: normalne na zewnątrz zależą od kierunku obiegu
    area = sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))
    # współrzędne ekranowe (y w dół): dodatnie pole = obieg zgodny z ruchem wskazówek, normalna zewnętrzna = kierunek − 90°
    sgn = 1.0 if area > 0 else -1.0
    outer, inner = [], []
    for i in range(n):
        p0, p, p1 = pts[i - 1], pts[i], pts[(i + 1) % n]
        a_in = math.atan2(p[1] - p0[1], p[0] - p0[0]) - sgn * math.pi / 2
        a_out = math.atan2(p1[1] - p[1], p1[0] - p[0]) - sgn * math.pi / 2
        turn = (a_out - a_in + math.pi) % (2 * math.pi) - math.pi
        steps = max(1, int(abs(turn) / math.radians(6)))
        for s in range(steps + 1):
            a = a_in + turn * s / steps
            outer.append((p[0] + half * math.cos(a), p[1] + half * math.sin(a)))
        a_mid = a_in + turn / 2
        miter = half / max(math.cos(turn / 2), 0.2)
        inner.append((p[0] - miter * math.cos(a_mid), p[1] - miter * math.sin(a_mid)))
    return outer, inner


def draw_mark(size, shield, cell, accent, bg=None, bg_radius_frac=0.20, favicon=False):
    """Znak na kwadracie size×size. favicon=True używa nieco większej geometrii i płytki w tle."""
    S = size * SS
    img = Image.new("RGBA", (S, S), CLEAR)
    d = ImageDraw.Draw(img)
    k = S / 100.0
    if bg is not None:
        d.rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * bg_radius_frac), fill=bg)
    geom = (10, 23, 92, 16) if favicon else (8, 22, 94, 14)
    outer, inner = _stroke_polygons(_shield_outline(k, geom), 4.5 * k)
    d.polygon(outer, fill=shield)
    d.polygon(inner, fill=bg if bg is not None else CLEAR)
    c, g = (13, 17) if favicon else (14, 18)
    x0 = y0 = (35 if favicon else 34)
    cells = [(x0, y0, cell), (x0 + g, y0, accent), (x0, y0 + g, cell), (x0 + g, y0 + g, cell)]
    for cx, cy, col in cells:
        d.rounded_rectangle([cx * k, cy * k, (cx + c) * k, (cy + c) * k], radius=2 * k, fill=col)
    return img.resize((size, size), Image.LANCZOS)


def draw_lockup(height, text_color, accent_color):
    """Logotyp: znak + „GOVai” (GOV bold, ai regular w akcencie). Geometria jak w logo-lockup-*.svg (viewBox 280×100)."""
    k = height / 100.0
    canvas = Image.new("RGBA", (int(280 * k), height), CLEAR)
    canvas.alpha_composite(draw_mark(height, text_color, text_color, accent_color), (0, 0))
    d = ImageDraw.Draw(canvas)
    bold = ImageFont.truetype(FONT_BOLD, int(46 * k))
    reg = ImageFont.truetype(FONT_REG, int(46 * k))
    x, baseline = int(112 * k), int(66 * k)
    d.text((x, baseline), "GOV", font=bold, fill=text_color, anchor="ls")
    x += d.textlength("GOV", font=bold) - 1.5 * k
    d.text((x, baseline), "ai", font=reg, fill=accent_color, anchor="ls")
    return canvas


def save_with_margin(img, path, margin_frac=0.08, bg=None):
    w, h = img.size
    mw, mh = int(w * margin_frac), int(h * margin_frac)
    canvas = Image.new("RGBA", (w + 2 * mw, h + 2 * mh), bg if bg else CLEAR)
    canvas.alpha_composite(img, (mw, mh))
    canvas.save(path)


# ── Znak samodzielny ──────────────────────────────────────────────────────────
save_with_margin(draw_mark(1024, NAVY, NAVY, BLUE), os.path.join(OUT, "logo-mark.png"))
save_with_margin(draw_mark(1024, WHITE, WHITE, BLUE_ON_DARK), os.path.join(OUT, "logo-mark-dark-bg.png"))
save_with_margin(draw_mark(1024, NAVY, NAVY, NAVY[:3] + (115,)), os.path.join(OUT, "logo-mark-mono-dark.png"))
save_with_margin(draw_mark(1024, WHITE, WHITE, WHITE[:3] + (115,)), os.path.join(OUT, "logo-mark-mono-light.png"))

# ── Logotyp pełny ──────────────────────────────────────────────────────────────
save_with_margin(draw_lockup(400, NAVY, BLUE), os.path.join(OUT, "logo-lockup-light-bg.png"), margin_frac=0.04)
save_with_margin(draw_lockup(400, WHITE, BLUE_ON_DARK), os.path.join(OUT, "logo-lockup-dark-bg.png"), margin_frac=0.04)

# ── Favicon (płytka granatowa, wiele rozdzielczości w jednym .ico) ─────────────
fav_master = draw_mark(512, WHITE, WHITE, BLUE_ON_DARK, bg=NAVY, favicon=True)
fav_master.save(os.path.join(OUT, "favicon-512.png"))
sizes = [16, 24, 32, 48, 64, 128, 256]
fav_images = [fav_master.resize((s, s), Image.LANCZOS) for s in sizes]
fav_images[0].save(os.path.join(OUT, "favicon.ico"), format="ICO",
                   sizes=[(s, s) for s in sizes], append_images=fav_images[1:])

# ── Podgląd (oba tła obok siebie) ──────────────────────────────────────────────
prev = Image.new("RGBA", (1240, 300), (240, 244, 248, 255))
ImageDraw.Draw(prev).rectangle([620, 0, 1240, 300], fill=(13, 27, 42, 255))
prev.alpha_composite(draw_lockup(160, NAVY, BLUE), (86, 70))
prev.alpha_composite(draw_lockup(160, WHITE, BLUE_ON_DARK), (706, 70))
prev.save(os.path.join(OUT, "_preview.png"))

print("OK — wygenerowano rastrowe wersje logo w", OUT)
