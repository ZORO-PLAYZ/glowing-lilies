#!/usr/bin/env python3
"""glowing_lilies.py -- generative ASCII lilies, drawn entirely with code.

Two glass-pink lilies and a bud bloom out of drifting smoke.  Each stem
lights up from the base and the light runs upward into the flower.

    python3 glowing_lilies.py                    # live, in a terminal
    python3 glowing_lilies.py --video lily.mp4   # 1080x1920 mp4 (needs ffmpeg)
    python3 glowing_lilies.py --still 6.5 a.png  # one frame as PNG
    python3 glowing_lilies.py --plain 6.5        # one frame as plain text

The terminal mode uses only the standard library.  The PNG and mp4 modes
use Pillow, ffmpeg, and (when installed) numpy, which makes painting the
frames several times faster.
"""

from __future__ import annotations

import argparse
import math
import os
import random
import shutil
import subprocess
import sys
import time

# --------------------------------------------------------------- palette ---

# Density ramp: space = black, '@' = fully lit.
RAMP = " .'`^\",:;Il!i><~+_-?][}{1)(|\\/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$"

FILL = (255.0, 78.0, 150.0)     # deep pink, translucent body
RIM = (255.0, 200.0, 226.0)     # pale rim light along the petal edges
CORE = (255.0, 196.0, 220.0)    # glowing throat
STAMEN = (255.0, 236.0, 240.0)  # filaments and anthers
STEM = (118.0, 214.0, 158.0)    # stem, unlit
STEM_HOT = (235.0, 255.0, 240.0)  # stem, lit by the travelling pulse
SMOKE = (112.0, 94.0, 152.0)    # cold violet smoke
SPORE = (255.0, 186.0, 216.0)   # floating pollen specks

LOOP = 18.0  # seconds per cycle

# Petal shading weights (tuned by eye).
PETAL_RIM = 1.60    # bright glass edge
PETAL_FILL = 0.15   # translucent body
PETAL_RIB = 0.45    # central vein
PETAL_TIP = 1.00    # glowing point
PETAL_WIDTH = 0.20  # tepal width relative to the flower radius
HALO = 0.06         # soft spill just outside the edge

# Each flower: centre, where its stem leaves the bottom of the frame, size,
# when the light pulse starts (start, duration) and when the bloom opens.
FLOWERS = (
    dict(x=-0.170, y=0.480, base=-0.330, size=0.400, tilt=-0.16,
         pulse=(2.2, 2.4), bloom=(4.6, 2.6)),
    dict(x=0.200, y=0.010, base=0.100, size=0.330, tilt=0.16,
         pulse=(4.4, 2.2), bloom=(6.6, 2.5)),
    dict(x=-0.060, y=-0.420, base=0.000, size=0.160, tilt=0.02,
         pulse=(7.0, 1.5), bloom=(8.5, 2.0)),
)

BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))

# ------------------------------------------------------------------ noise ---

_N = 64
_rng = random.Random(20240611)
_NOISE = [_rng.random() for _ in range(_N * _N)]
_MASK = _N - 1


def tex(x: float, y: float) -> float:
    """Bilinear, tiling value noise in [0, 1)."""
    xi = math.floor(x)
    yi = math.floor(y)
    xf = x - xi
    yf = y - yi
    xi &= _MASK
    yi &= _MASK
    x2 = (xi + 1) & _MASK
    y2 = (yi + 1) & _MASK
    a = _NOISE[yi * _N + xi]
    b = _NOISE[yi * _N + x2]
    c = _NOISE[y2 * _N + xi]
    d = _NOISE[y2 * _N + x2]
    u = xf * xf * (3.0 - 2.0 * xf)
    v = yf * yf * (3.0 - 2.0 * yf)
    return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v


def smoothstep(e0: float, e1: float, x: float) -> float:
    if e1 <= e0:
        return 1.0 if x >= e1 else 0.0
    t = (x - e0) / (e1 - e0)
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return t * t * (3.0 - 2.0 * t)


# A lily tepal is narrow at the base, widest around the middle and drawn out
# to a soft point.  This is the normalised half-width profile w(u), u in 0..1.
_A, _B = 0.42, 0.72
_PEAK = ((_A / (_A + _B)) ** _A) * ((_B / (_A + _B)) ** _B)


def shape(u: float) -> float:
    if u <= 0.0 or u >= 1.0:
        return 0.0
    return (u ** _A) * ((1.0 - u) ** _B) / _PEAK


# --------------------------------------------------------------- renderer ---

class LilyScene:
    """An additive RGB float buffer plus the drawing primitives."""

    def __init__(self, cols: int, rows: int, cell_aspect: float):
        self.cols = cols
        self.rows = rows
        # cell_aspect = cell width / cell height; world y spans -1..1.
        self.A = cols * cell_aspect / rows
        self.X = [((c + 0.5) / cols * 2.0 - 1.0) * self.A for c in range(cols)]
        self.Y = [1.0 - (r + 0.5) / rows * 2.0 for r in range(rows)]
        n = cols * rows
        self.r = [0.0] * n
        self.g = [0.0] * n
        self.b = [0.0] * n
        self.wind = 0.0
        self.gain = 1.0

    # -- helpers ------------------------------------------------------------

    def _col(self, x: float) -> float:
        return ((x / self.A + 1.0) * 0.5) * self.cols - 0.5

    def _row(self, y: float) -> float:
        return (1.0 - y) * 0.5 * self.rows - 0.5

    def _clear(self) -> None:
        self.r = [0.0] * (self.cols * self.rows)
        self.g = [0.0] * (self.cols * self.rows)
        self.b = [0.0] * (self.cols * self.rows)

    def _blob(self, x: float, y: float, sigma: float, gain: float, col) -> None:
        cols, rows, X, Y = self.cols, self.rows, self.X, self.Y
        if gain <= 0.0:
            return
        r0 = max(0, int(math.floor(self._row(y + sigma * 2.6))))
        r1 = min(rows - 1, int(math.ceil(self._row(y - sigma * 2.6))))
        c0 = max(0, int(math.floor(self._col(x - sigma * 2.6))))
        c1 = min(cols - 1, int(math.ceil(self._col(x + sigma * 2.6))))
        k = -1.0 / (2.0 * sigma * sigma)
        r_, g_, b_ = self.r, self.g, self.b
        cr, cg, cb = col
        for row in range(r0, r1 + 1):
            dy = Y[row] - y
            base = row * cols
            for c in range(c0, c1 + 1):
                dx = X[c] - x
                w = gain * math.exp((dx * dx + dy * dy) * k)
                if w > 0.012:
                    i = base + c
                    r_[i] += w * cr
                    g_[i] += w * cg
                    b_[i] += w * cb

    # -- layers -------------------------------------------------------------

    def smoke(self, t: float) -> None:
        cols, rows, X, Y = self.cols, self.rows, self.X, self.Y
        r_, g_, b_ = self.r, self.g, self.b
        sr, sg, sb = SMOKE
        gain = self.gain
        tex_ = tex
        sstep = smoothstep
        exp = math.exp
        t_a = t * 0.15
        t_b = t * 0.10
        t_c = t * 0.70
        for row in range(rows):
            y = Y[row]
            base = row * cols
            mask = gain * (0.10 + 0.34 * exp(-((y - 0.05) / 0.80) ** 2))
            y13 = y * 1.3
            vwy = y * 4.5 - t_c
            for c in range(cols):
                x = X[c]
                wx = x * 4.5 + 1.1 * tex_(x * 1.3 + 3.7, y13 - t_a)
                wy = vwy + 1.1 * tex_(x * 1.3 - 2.3, y13 + t_b)
                n = 0.65 * tex_(wx, wy) + 0.35 * tex_(wx * 2.3 + 5.0, wy * 2.3 - 3.0)
                s = sstep(0.52, 0.90, n) * mask
                if s > 0.004:
                    i = base + c
                    r_[i] += s * sr
                    g_[i] += s * sg
                    b_[i] += s * sb

    def stem(self, bx: float, by: float, tx: float, ty: float,
             pulse: float, gain: float) -> None:
        """Quadratic bezier stem with a light pulse running from base to tip."""
        cols, rows, X, Y = self.cols, self.rows, self.X, self.Y
        c1x = bx + (tx - bx) * 0.34 + self.wind * 0.9
        c1y = by + (ty - by) * 0.60
        a2 = by - 2.0 * c1y + ty
        b2 = 2.0 * (c1y - by)
        sigma = 0.0115
        inv = -1.0 / (2.0 * sigma * sigma)
        r_, g_, b_ = self.r, self.g, self.b
        hot = 0.0
        if 0.0 < pulse < 1.02:
            hot = 1.0
        r0 = max(0, int(math.floor(self._row(ty))))
        r1 = min(rows - 1, int(math.ceil(self._row(by))))
        for row in range(r0, r1 + 1):
            y = Y[row]
            if abs(a2) < 1e-9:
                tt = (y - by) / (ty - by)
            else:
                disc = b2 * b2 - 4.0 * a2 * (by - y)
                if disc < 0.0:
                    continue
                sq = math.sqrt(disc)
                t1 = (-b2 + sq) / (2.0 * a2)
                t2 = (-b2 - sq) / (2.0 * a2)
                tt = t1 if 0.0 <= t1 <= 1.0 else t2
            if tt < -0.03 or tt > 1.03:
                continue
            tt = 0.0 if tt < 0.0 else (1.0 if tt > 1.0 else tt)
            x = (1.0 - tt) ** 2 * bx + 2.0 * tt * (1.0 - tt) * c1x + tt * tt * tx

            lit = 0.13 + 0.34 * smoothstep(-0.03, 0.03, pulse - tt)
            p = 0.0
            if hot:
                p = 1.9 * math.exp(-((pulse - tt) / 0.075) ** 2)
                if tt < pulse:
                    p += 0.55 * math.exp(-(pulse - tt) / 0.20)
            w = (lit + p) * gain
            k = p / (p + lit + 1e-6)
            cr = STEM[0] + (STEM_HOT[0] - STEM[0]) * k
            cg = STEM[1] + (STEM_HOT[1] - STEM[1]) * k
            cb = STEM[2] + (STEM_HOT[2] - STEM[2]) * k

            fc = self._col(x)
            c0 = max(0, int(math.floor(fc)) - 2)
            c1 = min(cols - 1, int(math.ceil(fc)) + 2)
            base = row * cols
            for c in range(c0, c1 + 1):
                dx = X[c] - x
                ww = math.exp(dx * dx * inv)
                if ww > 0.02:
                    i = base + c
                    r_[i] += w * ww * cr
                    g_[i] += w * ww * cg
                    b_[i] += w * ww * cb

    def petal(self, cx: float, cy: float, ang: float, length: float,
              width: float, curl: float, gain: float) -> None:
        cols, rows, X, Y = self.cols, self.rows, self.X, self.Y
        if gain <= 0.0 or length <= 0.0:
            return
        ca = math.cos(ang)
        sa = math.sin(ang)
        reach = length + width
        c0 = max(0, int(math.ceil(self._col(cx - reach))))
        c1 = min(cols - 1, int(math.floor(self._col(cx + reach))))
        r0 = max(0, int(math.ceil(self._row(cy + reach))))
        r1 = min(rows - 1, int(math.floor(self._row(cy - reach))))
        if c0 > c1 or r0 > r1:
            return
        halo_w = 0.28 * width
        halo_inv = -1.0 / (2.0 * halo_w * halo_w)
        rib_w = 0.040 * width
        rib_inv = -1.0 / (2.0 * rib_w * rib_w)
        r_, g_, b_ = self.r, self.g, self.b
        fr, fg, fb = FILL
        rr, rg, rb = RIM
        for row in range(r0, r1 + 1):
            dy = Y[row] - cy
            base = row * cols
            for c in range(c0, c1 + 1):
                dx = X[c] - cx
                u = (dx * ca + dy * sa) / length
                if u < -0.02 or u > 1.0:
                    continue
                v = -dx * sa + dy * ca - curl * length * u * u
                hw = width * shape(u)
                if hw <= 1e-9:
                    continue
                d = abs(v)
                if d <= hw:
                    e = d / hw
                    e2 = e * e
                    rim = e2 * e2 * e
                    rib = math.exp(v * v * rib_inv)
                    tip = math.exp(-((1.0 - u) / 0.05) ** 2)
                    s = (PETAL_RIM * rim + PETAL_FILL * (1.0 - 0.55 * e2) + PETAL_RIB * rib + PETAL_TIP * tip) * gain
                    k = 0.92 * rim + 0.45 * rib + 0.80 * tip
                    if k > 1.0:
                        k = 1.0
                    i = base + c
                    r_[i] += s * (fr + (rr - fr) * k)
                    g_[i] += s * (fg + (rg - fg) * k)
                    b_[i] += s * (fb + (rb - fb) * k)
                else:
                    g = gain * HALO * math.exp((d - hw) * (d - hw) * halo_inv)
                    if g > 0.01:
                        i = base + c
                        r_[i] += g * fr
                        g_[i] += g * fg
                        b_[i] += g * fb

    def flower(self, f: dict, t: float) -> None:
        wind = self.wind
        cx = f["x"] + wind * 0.55
        cy = f["y"] + wind * 0.18
        size = f["size"]

        p_start, p_dur = f["pulse"]
        pulse = smoothstep(0.0, 1.0, (t - p_start) / p_dur)

        b_start, b_dur = f["bloom"]
        b = smoothstep(0.0, 1.0, (t - b_start) / b_dur)
        e = 1.0 - (1.0 - b) ** 3  # ease-out, opens quickly then settles

        flash = 0.0
        if t >= b_start:
            flash = 1.1 * math.exp(-((t - b_start) / 0.30) ** 2)

        length = size * (0.50 + 0.50 * e)
        width = size * PETAL_WIDTH * (0.30 + 0.70 * e)
        spread = 0.16 + 0.84 * e

        self.stem(f["base"], -1.06, cx, cy - size * 0.10, pulse, self.gain)

        for outer in (True, False):
            for k in range(6):
                if (k % 2 == 0) != outer:
                    continue
                ang = -math.pi * 0.5 + \
                    (f["tilt"] + math.radians(60.0 * k) + math.pi * 0.5) * spread
                ang += wind * 1.6 + math.sin(t * 1.7 + k * 1.31) * 0.022
                curl = (0.11 if outer else 0.07) * (0.30 + 0.70 * e)
                g = (0.62 if outer else 0.98) * (0.35 + 0.65 * e) + flash
                self.petal(cx, cy, ang,
                           length * (1.0 if outer else 0.92),
                           width * (1.0 if outer else 0.84),
                           curl, g * self.gain)

        # glowing throat
        self._blob(cx, cy, size * 0.11, 0.70 * self.gain * (0.30 + 0.70 * e), CORE)
        # soft aura so the flower reads as a light source
        if e > 0.02:
            self._blob(cx, cy, size * 0.42, 0.10 * self.gain * e, FILL)

        # stamens
        if e > 0.08:
            for k in range(6):
                ang = f["tilt"] + math.radians(60.0 * k + 30.0)
                L = size * 0.52 * e
                ex = cx + math.cos(ang) * L
                ey = cy + math.sin(ang) * L * 0.9
                steps = 7
                for s_i in range(steps + 1):
                    u = s_i / steps
                    sx = cx + (ex - cx) * u
                    sy = cy + (ey - cy) * u
                    self._blob(sx, sy, 0.0045, 0.55 * self.gain * e * (1.0 - 0.4 * u),
                               STAMEN)
                self._blob(ex, ey, 0.0075, 1.0 * self.gain * e, STAMEN)

    def spores(self, t: float) -> None:
        gain = self.gain
        for i in range(24):
            ph = i * 2.399963
            y = -1.02 + ((t * 0.055 + i * 0.137) % 1.9)
            x = math.sin(ph * 3.1) * 0.34 + 0.05 * math.sin(t * 0.9 + ph)
            a = 0.30 * (0.5 + 0.5 * math.sin(t * 1.3 + ph * 2.0))
            if a > 0.02:
                self._blob(x, y, 0.0055, a * gain, SPORE)

    def frame(self, t: float) -> "LilyScene":
        self.wind = 0.020 * math.sin(2.0 * math.pi * t / 5.5) + \
            0.010 * math.sin(2.0 * math.pi * t / 2.7 + 1.1)
        self.gain = smoothstep(0.0, 1.5, t) * (1.0 - smoothstep(16.3, 17.9, t))
        self._clear()
        if self.gain <= 0.0:
            return self
        self.smoke(t)
        for f in FLOWERS:
            self.flower(f, t)
        self.spores(t)

        # vignette
        cols, rows = self.cols, self.rows
        r_, g_, b_ = self.r, self.g, self.b
        for row in range(rows):
            ny = (row + 0.5) / rows * 2.0 - 1.0
            base = row * cols
            for c in range(cols):
                nx = ((c + 0.5) / cols * 2.0 - 1.0) * self.A
                v = 1.0 - 0.30 * (nx * nx + ny * ny) / (self.A * self.A + 1.0) * 1.6
                if v < 0.55:
                    v = 0.55
                i = base + c
                r_[i] *= v
                g_[i] *= v
                b_[i] *= v
        return self

    # -- quantisation -------------------------------------------------------

    def cells(self, seed: int = 0) -> list:
        """Return rows of (char, (r, g, b)) for the current buffer."""
        cols, rows = self.cols, self.rows
        rnd = random.Random(seed)
        r_, g_, b_ = self.r, self.g, self.b
        ramp_n = len(RAMP) - 1
        out = []
        for row in range(rows):
            line = []
            base = row * cols
            by = BAYER[row & 3]
            for c in range(cols):
                i = base + c
                R = r_[i] / 255.0
                G = g_[i] / 255.0
                B = b_[i] / 255.0
                if R + G + B < 0.010:
                    line.append((" ", (0, 0, 0)))
                    continue
                if R > 1.0:
                    R = 1.0
                if G > 1.0:
                    G = 1.0
                if B > 1.0:
                    B = 1.0
                lum = 0.299 * R + 0.587 * G + 0.114 * B
                lum = lum ** 1.22
                dith = (by[c & 3] + 0.5) / 16.0 - 0.5
                idx = int(lum * ramp_n + 0.5 + dith * 0.35 + (rnd.random() - 0.5) * 0.06)
                if idx < 0:
                    idx = 0
                elif idx > ramp_n:
                    idx = ramp_n
                line.append((RAMP[idx], (int(R * 255.0), int(G * 255.0), int(B * 255.0))))
            out.append(line)
        return out


# ------------------------------------------------------------------ modes ---

def terminal_play(args) -> None:
    ts = shutil.get_terminal_size((100, 40))
    cols = args.cols or max(40, ts.columns)
    rows = args.rows or max(20, ts.lines - 1)
    scene = LilyScene(cols, rows, 0.5)
    out = sys.stdout
    out.write("\x1b[?25l\x1b[2J")
    try:
        t0 = time.monotonic()
        nxt = t0
        while True:
            t = (time.monotonic() - t0) % LOOP
            grid = scene.frame(t).cells(int(t * 1000))
            if args.no_color:
                text = "\n".join("".join(ch for ch, _ in line) for line in grid)
            else:
                buf = ["\x1b[H"]
                for line in grid:
                    last = None
                    for ch, col in line:
                        if ch == " ":
                            buf.append(" ")
                            continue
                        if col != last:
                            buf.append("\x1b[38;2;%d;%d;%dm" % col)
                            last = col
                        buf.append(ch)
                    buf.append("\x1b[0m\n")
                text = "".join(buf)
            out.write(text)
            out.flush()
            nxt += 1.0 / args.fps
            delay = nxt - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                nxt = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        out.write("\x1b[0m\x1b[?25h\n")
        out.flush()


def find_ffmpeg() -> str | None:
    p = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    if p:
        return p
    for cand in (os.path.expanduser("~/.local/bin/ffmpeg"),):
        if os.path.isfile(cand):
            return cand
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def load_font(size: int, path: str | None = None):
    from PIL import ImageFont
    if path:
        return ImageFont.truetype(path, size)
    candidates = [
        "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/freefont/FreeMono.ttf",
    ]
    for p in candidates:
        if os.path.isfile(p):
            return ImageFont.truetype(p, size)
    raise SystemExit("No monospace font found; pass --font PATH")


class FramePainter:
    """Turns a grid of (char, rgb) cells into a glowing RGB image."""

    def __init__(self, width: int, height: int, font_size: int, glow: float,
                 font_path: str | None = None):
        self.font = load_font(font_size, font_path)
        self.adv = self.font.getlength("M")
        self.aw = int(math.ceil(self.adv - 1e-6))
        asc, desc = self.font.getmetrics()
        self.ascent = asc
        self.ch = max(int(round(font_size * 1.16)), asc + desc + 1)
        self.cols = max(20, width // self.aw)
        self.rows = max(10, height // self.ch)
        self.width = width
        self.height = height
        self.glow = glow
        self.x_off = (width - self.cols * self.aw) // 2
        self.y_off = (height - self.rows * self.ch) // 2
        self.cell_aspect = self.aw / self.ch
        self.chmap = {c: i for i, c in enumerate(RAMP)}
        try:
            import numpy as np
        except Exception:
            np = None
        self.np = np
        if np is not None:
            self._build_atlas()

    def _build_atlas(self) -> None:
        np = self.np
        from PIL import Image, ImageDraw
        atlas = np.zeros((len(RAMP), self.ch, self.aw), dtype=np.float32)
        for i, char in enumerate(RAMP):
            im = Image.new("L", (self.aw, self.ch), 0)
            ImageDraw.Draw(im).text((0, self.ascent), char, font=self.font,
                                    fill=255, anchor="ls")
            atlas[i] = np.asarray(im, dtype=np.float32) * (1.0 / 255.0)
        self.atlas = atlas

    def _glow(self, img):
        from PIL import Image, ImageFilter, ImageChops
        near = img.filter(ImageFilter.GaussianBlur(self.glow))
        near = near.point(lambda v: int(min(255, v * 0.95)))
        # wide halo at 1/4 resolution: same look, a fraction of the cost
        small = img.resize((max(1, self.width // 4), max(1, self.height // 4)),
                           Image.BILINEAR)
        small = small.filter(ImageFilter.GaussianBlur(self.glow * 3.2 / 4.0))
        far = small.resize((self.width, self.height), Image.BILINEAR)
        far = far.point(lambda v: int(min(255, v * 1.15)))
        img = ImageChops.add(img, near)
        img = ImageChops.add(img, far)
        return img

    def paint_numpy(self, grid):
        np = self.np
        from PIL import Image
        rows, cols = self.rows, self.cols
        idx = np.zeros((rows, cols), dtype=np.int16)
        rgb = np.zeros((rows, cols, 3), dtype=np.float32)
        chmap = self.chmap
        for r, line in enumerate(grid):
            for c, (char, col) in enumerate(line):
                if char != " ":
                    i = chmap.get(char, 0)
                    if i:
                        idx[r, c] = i
                        rgb[r, c] = col
        rgb *= 1.0 / 255.0
        aw, ch = self.aw, self.ch
        out = np.zeros((rows * ch, cols * aw, 3), dtype=np.float32)
        atlas = self.atlas
        for r in range(rows):
            a = atlas[idx[r]]                       # (cols, ch, aw)
            blk = a[:, :, :, None] * rgb[r][:, None, None, :]
            out[r * ch:(r + 1) * ch] = blk.transpose(1, 0, 2, 3).reshape(
                ch, cols * aw, 3)
        arr = (out * 255.0 + 0.5).astype(np.uint8)
        img = Image.new("RGB", (self.width, self.height), (0, 0, 0))
        img.paste(Image.fromarray(arr, "RGB"), (self.x_off, self.y_off))
        if self.glow > 0:
            img = self._glow(img)
        return img

    def paint_pillow(self, grid):
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (self.width, self.height), (0, 0, 0))
        d = ImageDraw.Draw(img)
        aw, ch = self.aw, self.ch
        for row, line in enumerate(grid):
            y = self.y_off + row * ch + self.ascent
            for c, (char, col) in enumerate(line):
                if char != " ":
                    d.text((self.x_off + c * aw, y), char, font=self.font,
                           fill=col, anchor="ls")
        if self.glow > 0:
            img = self._glow(img)
        return img

    def paint(self, grid):
        if self.np is not None:
            return self.paint_numpy(grid)
        return self.paint_pillow(grid)


def render_still(args) -> None:
    t, path = args.still
    painter = FramePainter(args.width, args.height, args.font_size, args.glow, args.font)
    scene = LilyScene(painter.cols, painter.rows, painter.cell_aspect)
    grid = scene.frame(float(t)).cells(int(float(t) * 1000))
    painter.paint(grid).save(path)
    print(path)


def render_video(args) -> None:
    ff = find_ffmpeg()
    if not ff:
        raise SystemExit("ffmpeg not found: install it or set FFMPEG=/path/to/ffmpeg")
    painter = FramePainter(args.width, args.height, args.font_size, args.glow, args.font)
    scene = LilyScene(painter.cols, painter.rows, painter.cell_aspect)
    fps = args.fps
    n = int(round(args.seconds * fps))
    cmd = [
        ff, "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", "%dx%d" % (args.width, args.height),
        "-r", str(fps), "-i", "-",
        "-an", "-c:v", "libx264", "-preset", "medium", "-crf", str(args.crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        args.video,
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    t_start = time.monotonic()
    try:
        for i in range(n):
            t = i / fps
            grid = scene.frame(t).cells(i)
            img = painter.paint(grid)
            proc.stdin.write(img.tobytes())
            if i % fps == 0:
                el = time.monotonic() - t_start
                print("\rframe %d/%d  %.0fs" % (i, n, el), end="", file=sys.stderr)
    finally:
        proc.stdin.close()
        proc.wait()
    print("\r" + " " * 40 + "\r", end="", file=sys.stderr)
    print(args.video)


def render_plain(args) -> None:
    t = args.plain
    cols = args.cols or 100
    rows = args.rows or 44
    scene = LilyScene(cols, rows, 0.5)
    grid = scene.frame(t).cells(int(t * 1000))
    print("\n".join("".join(ch for ch, _ in line) for line in grid))


def main() -> None:
    ap = argparse.ArgumentParser(description="Generative ASCII lilies.")
    ap.add_argument("--video", metavar="PATH", help="render an mp4 here")
    ap.add_argument("--still", nargs=2, metavar=("TIME", "PATH"),
                    help="render a single frame as png")
    ap.add_argument("--plain", type=float, metavar="TIME",
                    help="print a single frame as plain text")
    ap.add_argument("--seconds", type=float, default=LOOP)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--width", type=int, default=1080)
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--font-size", type=int, default=12)
    ap.add_argument("--font", help="path to a monospace ttf")
    ap.add_argument("--glow", type=float, default=7.0)
    ap.add_argument("--crf", type=int, default=18)
    ap.add_argument("--cols", type=int)
    ap.add_argument("--rows", type=int)
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()

    if args.video:
        render_video(args)
    elif args.still:
        render_still(args)
    elif args.plain is not None:
        render_plain(args)
    else:
        terminal_play(args)


if __name__ == "__main__":
    main()
