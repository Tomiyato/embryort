#!/usr/bin/env python3
"""
EmbryoRT demo film renderer (v2).

Builds the hackathon demo video from the project's own artefacts:

  out/vo/*.mp3              voiceover, one file per scene (host/voiceover.json)
  out/frames/*.pgm          real frames from the EmbryoRT specimen generator
  out/results.json          the run's report (read at render time, never cached)
  out/jitter.png            the run's latency chart
  out/serial.log            the QNX console log of the run
  out/live/qemu_live.mp4    unedited screen recording of the QEMU console
  out/live/marks.json       {"rt_start": s, "nonrt_start": s, "end": s}

Every number on screen comes from those files. Frames are rendered with
Pillow/numpy and piped as raw RGB into ffmpeg; the voiceover is placed at
the scene offsets and muxed as AAC.

    python host/make_film.py [--out out/embryort-demo-v2.mp4] [--preview SCENE]
    python host/make_film.py --quick-stills        # PNG per scene, no encode
    python host/make_film.py --stills              # full render, then stills

Temporary files go to out/film_tmp/ only.
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
TMP = OUT / "film_tmp"

W, H, FPS = 1920, 1080, 30
BG = (11, 15, 20)
FG = (201, 209, 217)
DIM = (125, 133, 144)
FAINT = (48, 58, 70)
PANEL = (17, 23, 31)
GREEN = (63, 185, 80)
RED = (248, 81, 73)
BLUE = (88, 166, 255)
AMBER = (210, 153, 34)

LEAD = 0.20          # voice starts this long after the scene starts
GAP = 0.60           # scene = mp3 duration + GAP
XFADE = 0.50         # crossfade between scenes, centred on the boundary
EXPECTED_VO = {"04_rt": 20.0, "05_nonrt": 10.0}

FONT_FILES = {
    "ui": "segoeui.ttf",
    "uib": "segoeuib.ttf",
    "uisb": "seguisb.ttf",
    "uil": "segoeuil.ttf",
    "mono": "consola.ttf",
    "monob": "consolab.ttf",
}
FONT_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"

SCENE_ORDER = ["timelapse", "architecture", "setup", "live_rt", "live_nonrt",
               "chart", "closing"]


# ---------------------------------------------------------------- helpers

def clamp01(x):
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def ease_out(x):
    x = clamp01(x)
    return 1 - (1 - x) ** 3


def ease_io(x):
    x = clamp01(x)
    return 4 * x * x * x if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def ramp(t, t0, dur=0.6):
    """0 before t0, eased to 1 over dur."""
    return ease_out((t - t0) / dur) if dur > 0 else float(t >= t0)


def window(t, a, b, up=0.35, down=0.45):
    """Smooth 0->1->0 over [a, b]."""
    return min(ease_io((t - a) / up), 1 - ease_io((t - b) / down))


def mix(c1, c2, k):
    k = clamp01(k)
    return tuple(int(round(c1[i] + (c2[i] - c1[i]) * k)) for i in range(3))


@lru_cache(maxsize=None)
def font(key, size):
    return ImageFont.truetype(str(FONT_DIR / FONT_FILES[key]), size)


PAD = 6


@lru_cache(maxsize=8192)
def tsprite(s, fk, size, color):
    """Antialiased text as an RGBA sprite. Top of the sprite (minus PAD) is the ascender line."""
    f = font(fk, size)
    asc, desc = f.getmetrics()
    w = int(math.ceil(f.getlength(s))) + 2 * PAD
    im = Image.new("RGBA", (max(w, 1), asc + desc + 2 * PAD), color + (0,))
    ImageDraw.Draw(im).text((PAD, PAD), s, font=f, fill=color + (255,))
    return im


def tw(s, fk, size):
    return font(fk, size).getlength(s)


@lru_cache(maxsize=4096)
def _alpha_lut(a256):
    return [int(v * a256 / 256 + 0.5) for v in range(256)]


def blit(img, spr, x, y, alpha=1.0):
    if alpha <= 0.004:
        return
    x, y = int(round(x)), int(round(y))
    if alpha >= 0.996:
        img.paste(spr, (x, y), spr)
    else:
        m = spr.getchannel("A").point(_alpha_lut(int(alpha * 256)))
        img.paste(spr, (x, y), m)


def text(img, x, y, s, fk, size, color, alpha=1.0, anchor="l"):
    """Draw text with its ascender line at y. anchor: l, c, r."""
    if not s:
        return
    spr = tsprite(s, fk, size, tuple(color))
    w = spr.width - 2 * PAD
    if anchor == "c":
        x -= w / 2
    elif anchor == "r":
        x -= w
    blit(img, spr, x - PAD, y - PAD, alpha)


def textb(img, x, y_base, s, fk, size, color, alpha=1.0, anchor="l"):
    """Like text(), but y is the baseline, so mixed fonts line up."""
    asc = font(fk, size).getmetrics()[0]
    text(img, x, y_base - asc, s, fk, size, color, alpha, anchor)


def wrap(s, fk, size, width):
    words, lines, cur = s.split(), [], ""
    for w_ in words:
        cand = (cur + " " + w_).strip()
        if tw(cand, fk, size) <= width or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w_
    if cur:
        lines.append(cur)
    return lines


@lru_cache(maxsize=512)
def panel(w, h, r, fill, outline, width=3, ss=3):
    """Antialiased rounded rectangle sprite (RGBA)."""
    big = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle([0, 0, w * ss - 1, h * ss - 1], radius=r * ss,
                        fill=(fill + (255,)) if fill else None,
                        outline=(outline + (255,)) if outline else None,
                        width=width * ss)
    return big.resize((w, h), Image.LANCZOS)


@lru_cache(maxsize=256)
def glow(w, h, r, color, g=26, strength=0.9):
    big = Image.new("RGBA", (w + 2 * g, h + 2 * g), color + (0,))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle([g, g, g + w, g + h], radius=r, outline=color + (int(255 * strength),), width=8)
    return big.filter(ImageFilter.GaussianBlur(g / 2.2))


@lru_cache(maxsize=64)
def dot(d_, color, ss=4):
    big = Image.new("RGBA", (d_ * ss, d_ * ss), color + (0,))
    ImageDraw.Draw(big).ellipse([0, 0, d_ * ss - 1, d_ * ss - 1], fill=color + (255,))
    return big.resize((d_, d_), Image.LANCZOS)


def aa_line(img, pts, color, width=3, alpha=1.0, arrow=False, dash=None):
    """Antialiased polyline drawn via a supersampled patch."""
    ss = 3
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    m = 16
    x0, y0 = int(min(xs)) - m, int(min(ys)) - m
    x1, y1 = int(max(xs)) + m, int(max(ys)) + m
    pw, ph = x1 - x0, y1 - y0
    big = Image.new("RGBA", (pw * ss, ph * ss), color + (0,))
    d = ImageDraw.Draw(big)
    P = [((x - x0) * ss, (y - y0) * ss) for x, y in pts]
    c = color + (255,)
    for a, b in zip(P, P[1:]):
        if dash:
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            n = max(1, int(L / (dash * 2 * ss)))
            for i in range(n):
                s0, s1 = i / n, (i + 0.5) / n
                d.line([(a[0] + (b[0] - a[0]) * s0, a[1] + (b[1] - a[1]) * s0),
                        (a[0] + (b[0] - a[0]) * s1, a[1] + (b[1] - a[1]) * s1)], fill=c, width=width * ss)
        else:
            d.line([a, b], fill=c, width=width * ss)
    if arrow:
        a, b = P[-2], P[-1]
        ang = math.atan2(b[1] - a[1], b[0] - a[0])
        L = 16 * ss
        tri = [b,
               (b[0] - L * math.cos(ang - 0.45), b[1] - L * math.sin(ang - 0.45)),
               (b[0] - L * math.cos(ang + 0.45), b[1] - L * math.sin(ang + 0.45))]
        d.polygon(tri, fill=c)
    spr = big.resize((pw, ph), Image.LANCZOS)
    blit(img, spr, x0, y0, alpha)


def make_background():
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    r = np.sqrt(((xx - W * 0.5) / W) ** 2 + ((yy - H * 0.45) / H) ** 2)
    k = np.clip(1 - r * 1.6, 0, 1)[..., None] ** 1.5
    base = np.array(BG, np.float32)
    lift = np.array((19, 25, 33), np.float32)
    arr = base + (lift - base) * k
    return Image.fromarray(arr.astype(np.uint8), "RGB")


BACKGROUND = None


def bg():
    global BACKGROUND
    if BACKGROUND is None:
        BACKGROUND = make_background()
    return BACKGROUND.copy()


def chapter(img, n, title, alpha=1.0):
    text(img, 80, 44, f"{n:02d}", "monob", 28, AMBER, alpha)
    text(img, 130, 44, title.upper(), "uisb", 28, DIM, alpha)


def fmt_ms_spoken(us):
    """Same rounding as host/tts.py, so the screen matches the voice."""
    v = int(us) / 1000.0
    return f"{v:.1f} ms" if v < 10 else f"{v:.0f} ms"


def fmt_us(us):
    us = int(us)
    if us < 1000:
        return f"{us} \u00b5s"
    if us < 1_000_000:
        v = us / 1000
        return f"{v:.2f} ms" if v < 10 else f"{v:.1f} ms"
    return f"{us / 1e6:.2f} s"


def mmss(sec, tenths=False):
    sec = max(0.0, sec)
    m = int(sec // 60)
    s = sec - 60 * m
    return f"{m:02d}:{s:04.1f}" if tenths else f"{m:02d}:{int(s):02d}"


# ---------------------------------------------------------------- data

def ffprobe_duration(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True)
        return float(out.stdout.strip())
    except Exception:
        return None


def ffprobe_size(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    w_, h_ = out.stdout.strip().split(",")[:2]
    return int(w_), int(h_)


def silences(path):
    """[(start, end)] of silent stretches, plus the file duration."""
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
                        "silencedetect=noise=-38dB:d=0.18", "-f", "null", "-"],
                       capture_output=True, text=True)
    out, cur = [], None
    for line in p.stderr.splitlines():
        m = re.search(r"silence_start: (-?[\d.]+)", line)
        if m:
            cur = max(0.0, float(m.group(1)))
        m = re.search(r"silence_end: ([\d.]+)", line)
        if m and cur is not None:
            out.append((cur, float(m.group(1))))
            cur = None
    return out


def spoken_sentences(text_):
    """Split voiceover text into spoken sentences, with a weight per sentence."""
    t = re.sub(r"\{[A-Z_]+\}", "300", text_)
    parts = re.split(r"(?<=[.?!])\s+", t.strip())
    out = []
    for p in parts:
        pause = 14 * len(re.findall(r"\[(short pause|pause|long pause)\]", p))
        clean = re.sub(r"\[[^\]]*\]", "", p).strip()
        if clean:
            out.append((clean, len(clean) + 4 + pause))
        elif out:
            out[-1] = (out[-1][0], out[-1][1] + pause)
    return out


def sentence_times(seg_text, mp3, dur):
    """Approximate (start, end) of each spoken sentence, in scene-local seconds.

    Splits the speech span in proportion to sentence length, then snaps each
    boundary to the nearest detected pause in the mp3 (if any)."""
    sents = spoken_sentences(seg_text)
    s0, s1 = 0.0, dur
    sil = []
    if mp3 is not None and mp3.exists():
        sil = silences(mp3)
        if sil and sil[0][0] <= 0.05:
            s0 = sil[0][1]
        if sil and sil[-1][1] >= dur - 0.05:
            s1 = sil[-1][0]
        sil = [s for s in sil if s[0] > s0 + 0.05 and s[1] < s1 - 0.05]
    total = sum(w_ for _, w_ in sents) or 1
    bounds, acc = [s0], 0
    for _, w_ in sents[:-1]:
        acc += w_
        bounds.append(s0 + (s1 - s0) * acc / total)
    bounds.append(s1)
    # merge touching pauses, then match boundaries to pauses in order, favouring
    # long pauses near the proportional estimate (sentence breaks are the long ones)
    merged = []
    for a_, b_ in sil:
        if merged and a_ - merged[-1][1] < 0.08:
            merged[-1] = (merged[-1][0], b_)
        else:
            merged.append((a_, b_))
    est = bounds[1:-1]
    nb, ns = len(est), len(merged)
    memo = {}

    def best(i, j):
        if i == nb:
            return 0.0, []
        key = (i, j)
        if key in memo:
            return memo[key]
        sc, pick = best(i + 1, j)
        sc, pick = sc - 0.12, [None] + pick
        for k in range(j, ns):
            a_, b_ = merged[k]
            dev = abs((a_ + b_) / 2 - est[i])
            if dev > 4.0:
                continue
            s2, p2 = best(i + 1, k + 1)
            s2 += (b_ - a_) - 0.04 * dev
            if s2 > sc:
                sc, pick = s2, [k] + p2
        memo[key] = (sc, pick)
        return memo[key]

    _, picks = best(0, 0)
    for i, k in enumerate(picks):
        if k is not None:
            bounds[i + 1] = merged[k][1] - 0.04
    for i in range(1, len(bounds)):
        bounds[i] = max(bounds[i], bounds[i - 1] + 0.2)
    return [(txt, LEAD + bounds[i], LEAD + bounds[i + 1]) for i, (txt, _) in enumerate(sents)]


def load_results():
    path = OUT / "results.json"
    data = json.load(open(path, encoding="utf-8"))
    by = {r.get("mode"): r for r in data.get("reports", [])}
    return by, data


def load_facts():
    facts = {"stress": None, "vcpus": None, "prio": None}
    serial = OUT / "serial.log"
    if serial.exists():
        s = serial.read_text(errors="replace")
        m = re.search(r"STRESS starting (\d+) threads", s)
        if m:
            facts["stress"] = int(m.group(1))
        m = re.search(r"CAPTURE mode=rt prio=(\d+)", s)
        if m:
            facts["prio"] = int(m.group(1))
    rd = ROOT / "host" / "run_demo.py"
    if rd.exists():
        m = re.search(r'"-smp",\s*"(\d+)"', rd.read_text(errors="replace"))
        if m:
            facts["vcpus"] = int(m.group(1))
    return facts


# ---------------------------------------------------------------- embryo imagery

def _tint_lut():
    stops = [(0.00, (5, 6, 8)), (0.12, (16, 11, 8)), (0.40, (96, 56, 24)),
             (0.72, (222, 164, 92)), (1.00, (255, 242, 220))]
    xs = np.linspace(0, 1, 256)
    lut = np.zeros((256, 3), np.float32)
    for c in range(3):
        lut[:, c] = np.interp(xs, [s[0] for s in stops], [s[1][c] for s in stops])
    return lut


TINT = _tint_lut()


@lru_cache(maxsize=8)
def vignette(size):
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    r = np.sqrt((xx - size / 2 + 0.5) ** 2 + (yy - size / 2 + 0.5) ** 2) / (size / 2)
    m = np.clip((1.0 - r) / 0.24, 0, 1)
    return (m * m * (3 - 2 * m))[..., None]


@lru_cache(maxsize=300)
def embryo(seq, size, crop=3):
    """Real generator frame -> smooth upscale -> warm darkfield tint -> soft vignette (float32 RGB)."""
    p = OUT / "frames" / f"frame_{seq:05d}.pgm"
    im = Image.open(p).convert("L")
    if crop:
        im = im.crop((crop, crop, im.width - crop, im.height - crop))
    blur = 0.8 if size > 200 else 0.5
    im = im.filter(ImageFilter.GaussianBlur(blur)).resize((size, size), Image.LANCZOS)
    a = np.asarray(im, np.float32)
    n = np.clip((a - 24.0) / 215.0, 0, 1) ** 1.05
    return TINT[(n * 255).astype(np.uint8)]


@lru_cache(maxsize=16)
def vignette_mask(size, a256=256):
    m = vignette(size)[..., 0] * (a256 / 256)
    return Image.fromarray((m * 255).astype(np.uint8), "L")


def embryo_img(seq_a, seq_b, k, size, alpha=1.0):
    """(RGB image, L mask): paste with the mask so the view fades into the background."""
    a = embryo(seq_a, size)
    if k <= 0.001 or seq_a == seq_b:
        arr = a
    elif k >= 0.999:
        arr = embryo(seq_b, size)
    else:
        b = embryo(seq_b, size)
        arr = a + (b - a) * k
    rgb = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
    return rgb, vignette_mask(size, int(round(clamp01(alpha) * 32)) * 8)


def stage_of(seq):
    return ["1-cell", "2-cell", "4-cell", "8-cell"][seq // 16] if seq < 64 else "blastocyst"


def pchip(xs, ys):
    xs, ys = list(map(float, xs)), list(map(float, ys))
    n = len(xs)
    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    d = [(ys[i + 1] - ys[i]) / h[i] for i in range(n - 1)]
    m = [0.0] * n
    m[0], m[-1] = d[0] * 0.5, d[-1]
    for i in range(1, n - 1):
        if d[i - 1] * d[i] <= 0:
            m[i] = 0.0
        else:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])

    def f(x):
        if x <= xs[0]:
            return ys[0] + m[0] * (x - xs[0])
        if x >= xs[-1]:
            return ys[-1] + m[-1] * (x - xs[-1])
        i = max(0, min(n - 2, int(np.searchsorted(xs, x)) - 1))
        hh = h[i]
        s = (x - xs[i]) / hh
        h00 = 2 * s ** 3 - 3 * s ** 2 + 1
        h10 = s ** 3 - 2 * s ** 2 + s
        h01 = -2 * s ** 3 + 3 * s ** 2
        h11 = s ** 3 - s ** 2
        return h00 * ys[i] + h10 * hh * m[i] + h01 * ys[i + 1] + h11 * hh * m[i + 1]
    return f


# ---------------------------------------------------------------- scenes

class Scene:
    name = ""
    number = 0

    def __init__(self, ctx, seg, dur, sents):
        self.ctx, self.seg, self.dur, self.sents = ctx, seg, dur, sents

    def S(self, i, default_frac=None):
        """Start time of sentence i (clamped to the last)."""
        if not self.sents:
            return (default_frac or 0) * self.dur
        i = max(0, min(i, len(self.sents) - 1))
        return self.sents[i][1]

    def E(self, i):
        if not self.sents:
            return self.dur
        i = max(0, min(i, len(self.sents) - 1))
        return self.sents[i][2]

    def find(self, word, default=0):
        for i, (s, _, _) in enumerate(self.sents):
            if word.lower() in s.lower():
                return i
        return default

    def render(self, t):
        raise NotImplementedError

    def close(self):
        pass


# 1 ------------------------------------------------------------- timelapse

class Timelapse(Scene):
    name, number = "timelapse", 1
    K_LATE, LATE_BY, K_MISS, LAST = 30, 0.45, 32, 95
    VIEW = 860
    MIN_PER_FRAME = 10

    def __init__(self, *a):
        super().__init__(*a)
        D = self.dur
        il = self.find("lands late", max(0, len(self.sents) - 3))
        iq = self.find("question", max(0, len(self.sents) - 2))
        tl = self.S(il)
        tq = max(self.S(iq), tl + 2.5)
        self.tl, self.tq = tl, tq
        self.question = self.sents[-1][0] if self.sents else ""
        self.q_t = self.S(len(self.sents) - 1)
        k0 = min(3.4, tl * 0.25)
        keys = [(0, 0.0), (k0, 1.25), (tl - 0.25, self.K_LATE - 0.55),
                (tq, self.K_MISS + 1.3), (D - 0.9, self.LAST + 0.35), (D + 2.0, self.LAST + 0.9)]
        xs, ys = zip(*keys)
        self.c = pchip(xs, ys)
        grid_t = np.linspace(0, D + 2.0, int((D + 2.0) * 240))
        grid_c = np.array([self.c(x) for x in grid_t])
        grid_c = np.maximum.accumulate(grid_c)
        arr = []
        for k in range(self.LAST + 1):
            if k == self.K_MISS:
                continue
            ca = k + (self.LATE_BY if k == self.K_LATE else 0.0)
            arr.append((k, ca, float(np.interp(ca, grid_c, grid_t))))
        self.arr = arr
        self.arr_t = np.array([a[2] for a in arr])

    def arrived(self, t):
        i = int(np.searchsorted(self.arr_t, t, side="right")) - 1
        return max(0, i)

    def render(self, t):
        img = bg()
        c = self.c(t)
        idx = self.arrived(t)
        seq, ca, ta = self.arr[idx]
        prev = self.arr[idx - 1] if idx > 0 else self.arr[0]
        span = max(0.05, ta - prev[2]) if idx > 0 else 1
        k = ease_io((t - ta) / min(0.35, 0.6 * span)) if idx > 0 else 1
        # left: specimen
        V = self.VIEW
        vx, vy = 70, 150
        rgb, msk = embryo_img(prev[0], seq, k, V)
        img.paste(rgb, (vx, vy), msk)
        late_now = (self.K_LATE <= c < self.K_LATE + self.LATE_BY)
        miss_now = (self.K_MISS <= c < self.K_MISS + 1)
        cap_col = RED if (late_now or miss_now) else DIM
        cap = f"frame_{seq:05d}.pgm"
        if late_now:
            cap += "   next frame late"
        elif miss_now:
            cap += "   next frame missing"
        textb(img, vx + V / 2, 1012, cap, "mono", 28, cap_col, anchor="c")

        hud = ramp(t, 0.3, 0.9) * (1 - ramp(t, self.tq, 0.7))
        chapter(img, self.number, "the clock", ramp(t, 0.2, 0.8))
        if hud > 0.01:
            self.hud(img, t, c, seq, late_now, miss_now, hud)
        qa = ramp(t, self.tq + 0.35, 0.8)
        if qa > 0.01:
            self.question_panel(img, t)
        textb(img, 1020, 1012, "synthetic specimen (EmbryoRT generator) \u00b7 1 frame = 10 min",
              "ui", 28, DIM, ramp(t, 1.0, 1.0) * 0.9)
        return img

    def hud(self, img, t, c, seq, late_now, miss_now, a):
        x0 = 1020
        text(img, x0, 150, "INCUBATION TIME", "uisb", 28, DIM, a)
        mins = int(max(0, c) * self.MIN_PER_FRAME)
        text(img, x0, 186, f"{mins // 60:02d}:{mins % 60:02d}", "mono", 112, FG, a)
        text(img, x0 + 330, 252, "h : min", "ui", 30, DIM, a)
        text(img, x0, 350, "FRAME", "uisb", 28, DIM, a)
        text(img, x0, 386, f"{seq:03d}", "mono", 64, FG, a)
        text(img, x0 + 250, 350, "STAGE", "uisb", 28, DIM, a)
        text(img, x0 + 250, 386, stage_of(seq), "uisb", 60, AMBER, a)

        # ring countdown to the next capture
        v = (self.c(t + 0.04) - self.c(t)) / 0.04
        period = 1 / max(v, 1e-3)
        ra = a * clamp01((period - 0.12) / 0.25)
        cx, cy, R = x0 + 95, 600, 88
        frac = c - math.floor(c)
        red = late_now or miss_now
        if ra > 0.01:
            prog = 1.0 if red else frac
            blit(img, ring_sprite(R, prog, RED if red else GREEN), cx - R - 8, cy - R - 8, ra)
        text(img, x0 + 230, 540, "NEXT CAPTURE", "uisb", 28, DIM, a)
        if late_now:
            text(img, x0 + 230, 578, "overdue", "mono", 56, RED, a)
        elif miss_now:
            text(img, x0 + 230, 578, "missing", "mono", 56, RED, a)
        else:
            text(img, x0 + 230, 578, "in " + mmss((1 - frac) * self.MIN_PER_FRAME * 60), "mono", 56,
                 FG, ra if ra > 0.05 else a * 0.5)
        text(img, x0 + 230, 646, "fixed cadence, every 10 min", "ui", 28, DIM, a)
        self.strip(img, t, c, a)

    def strip(self, img, t, c, a):
        x0, x1, y0, hh, sp = 1020, 1800, 770, 60, 56
        text(img, x0, y0 - 46, "CAPTURE CADENCE", "uisb", 28, DIM, a)
        xn = x1 - 20
        aa_line(img, [(x0, y0 + hh + 1), (x1, y0 + hh + 1)], FAINT, 2, a)
        kmax = int(math.floor(c))
        for kk in range(kmax - 15, kmax + 1):
            if kk < 0:
                continue
            gx = xn - (c - kk) * sp
            if gx < x0 - 10:
                continue
            ea = a * clamp01((gx - x0) / 120)
            img_d = ImageDraw.Draw(img)
            img_d.line([(gx, y0 + hh - 10), (gx, y0 + hh)], fill=mix(BG, FAINT, ea * 2), width=2)
            if kk == self.K_MISS:
                blit(img, panel(28, hh, 5, None, RED, 2), gx - 14, y0, ea)
                text(img, gx, y0 + hh + 10, "missing", "uisb", 28, RED, ea, anchor="c")
                continue
            ca = kk + (self.LATE_BY if kk == self.K_LATE else 0)
            if c < ca:
                if kk == self.K_LATE:
                    pulse = 0.55 + 0.45 * math.cos(t * 2 * math.pi * 2.5)
                    blit(img, panel(28, hh, 5, None, RED, 2), gx - 14, y0, ea * pulse)
                continue
            tx = xn - (c - ca) * sp
            col = RED if kk == self.K_LATE else (150, 160, 172)
            blit(img, panel(10, hh, 3, col, None, 0), tx - 5, y0, ea)
            if kk == self.K_LATE:
                aa_line(img, [(gx, y0 + hh / 2), (tx - 6, y0 + hh / 2)], RED, 2, ea)
                text(img, (gx + tx) / 2, y0 + hh + 10, "late", "uisb", 28, RED, ea, anchor="c")
        # now marker
        aa_line(img, [(xn, y0 - 8), (xn, y0 + hh + 4)], AMBER, 2, a)

    def question_panel(self, img, t):
        x0, y0 = 1020, 300
        text(img, x0, y0 - 70, "THE QUESTION", "uisb", 30, AMBER, ramp(t, self.tq + 0.2, 0.7))
        lines = wrap(self.question, "uisb", 66, 800)
        start = max(self.q_t - 0.2, self.tq + 0.4)
        for i, ln in enumerate(lines):
            la = ramp(t, start + i * 0.45, 0.7)
            text(img, x0, y0 + i * 92 + (1 - la) * 18, ln, "uisb", 66, FG, la)


@lru_cache(maxsize=256)
def _ring(R, q, color):
    ss, pad = 3, 8
    S = (2 * R + 2 * pad) * ss
    big = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    box = [pad * ss, pad * ss, S - pad * ss, S - pad * ss]
    d.ellipse(box, outline=FAINT + (255,), width=10 * ss)
    if q > 0:
        d.arc(box, -90, -90 + 360 * q / 120, fill=color + (255,), width=10 * ss)
    return big.resize((2 * R + 2 * pad, 2 * R + 2 * pad), Image.LANCZOS)


def ring_sprite(R, prog, color):
    return _ring(R, int(round(clamp01(prog) * 120)), color)


# 2 ------------------------------------------------------------- architecture

class Architecture(Scene):
    name, number = "architecture", 2

    BLOCKS = {
        "capture": (100, 250, 520, 320, GREEN, [
            ("QNX resource manager", "ui", FG), ("/dev/embryo/ctl", "mono", BLUE),
            ("SCHED_FIFO \u00b7 prio {prio}", "mono", FG), ("absolute deadlines", "ui", FG),
            ("CLOCK_MONOTONIC", "mono", FG)]),
        "scorer": (1300, 250, 520, 320, AMBER, [
            ("image scoring worker", "ui", FG), ("SCHED_OTHER", "mono", FG),
            ("allowed to be slow", "ui", FG), ("allowed to crash", "ui", FG)]),
        "supervisor": (1300, 700, 520, 220, BLUE, [
            ("heartbeat watchdog", "ui", FG), ("restarts a dead scorer", "ui", FG)]),
        "report": (100, 700, 520, 220, FG, [
            ("reads stats via devctl", "ui", FG), ("frames \u00b7 misses \u00b7 latency", "ui", FG)]),
    }

    def __init__(self, *a):
        super().__init__(*a)
        prio = self.ctx["facts"].get("prio") or 20
        self.sprites = {}
        for name, (x, y, w_, h_, col, lines) in self.BLOCKS.items():
            self.sprites[name] = self.block(name, w_, h_, col, lines, prio)
            if name == "scorer":
                self.sprites["scorer_dead"] = self.block(name, w_, h_, RED, lines, prio, dead=True)
        n = len(self.sents)
        self.t_cap = self.S(self.find("resource manager", 1))
        self.t_ring = self.S(self.find("deadlines", 2))
        self.t_sco = self.S(self.find("ordinary priority", 3))
        self.t_crash = self.S(self.find("crash", 4)) + 0.9
        self.t_sup = self.S(self.find("supervisor", n - 1))
        self.t_restore = self.t_sup + 0.5 * (self.E(n - 1) - self.t_sup)
        self.t_rep = max(self.t_restore + 0.6, self.dur - 2.6)

    @staticmethod
    def block(name, w_, h_, col, lines, prio, dead=False):
        spr = panel(w_, h_, 18, PANEL, col, 3).copy()
        title = tsprite(name, "uib", 46, col)
        spr.alpha_composite(title, (28 - PAD, 22 - PAD))
        y = 92
        for s, fk, c in lines:
            s = s.format(prio=prio)
            ts = tsprite(s, fk, 30, c)
            spr.alpha_composite(ts, (30 - PAD, y - PAD))
            y += 42
        if dead:
            badge = tsprite("CRASHED", "monob", 30, RED)
            spr.alpha_composite(badge, (w_ - 28 - badge.width + PAD, 30 - PAD))
        return spr

    def level(self, t, intro, hot_a, hot_b):
        base = 0.42 * ramp(t, intro, 0.7)
        h = window(t, hot_a, hot_b) if hot_b > hot_a else 0
        return base, h

    def draw_block(self, img, name, t, intro, ha, hb, after=0.62, key=None):
        x, y, w_, h_, col, _ = self.BLOCKS[name]
        base, h = self.level(t, intro, ha, hb)
        if t > hb:
            base = max(base, after * ramp(t, intro, 0.7))
        alpha = max(base, h) if t >= intro else 0
        alpha = max(alpha, base + (1 - base) * h)
        if h > 0.01:
            g = glow(w_, h_, 18, col if key != "scorer_dead" else RED)
            blit(img, g, x - 26, y - 26, h * 0.85)
        blit(img, self.sprites[key or name], x, y, alpha)
        return alpha

    def render(self, t):
        img = bg()
        chapter(img, self.number, "architecture", ramp(t, 0.1, 0.6))
        ta = ramp(t, 0.15, 0.8)
        text(img, 100, 112 + (1 - ta) * 14, "EmbryoRT on QNX 8.0", "uisb", 60, FG, ta)
        text(img, 100 + tw("EmbryoRT on QNX 8.0", "uisb", 60) + 28, 134,
             "one boot \u00b7 four processes", "ui", 32, DIM, ta * 0.9)
        intro = 0.4
        end = self.dur + 5

        a_cap = self.draw_block(img, "capture", t, intro, self.t_cap, self.t_sco)
        # scorer: amber -> red (crash) -> amber (restart)
        dead = window(t, self.t_crash, self.t_restore, 0.25, 0.4)
        a_sco = self.draw_block(img, "scorer", t, intro + 0.15, self.t_sco, self.t_sup)
        if dead > 0.01:
            x, y = self.BLOCKS["scorer"][:2]
            blit(img, glow(520, 320, 18, RED), x - 26, y - 26, dead * 0.8)
            blit(img, self.sprites["scorer_dead"], x, y, dead)
        ra = ramp(t, self.t_restore + 0.3, 0.5) * (1 - ramp(t, self.t_rep + 1.5, 0.6))
        if ra > 0.01:
            text(img, 1820 - 28, 280, "RESTARTED", "monob", 30, GREEN, ra, anchor="r")
        a_sup = self.draw_block(img, "supervisor", t, intro + 0.3, self.t_sup, end)
        a_rep = self.draw_block(img, "report", t, intro + 0.45, self.t_rep, end)

        # ring
        ring_hot = window(t, self.t_ring, self.t_sco)
        ring_a = ramp(t, intro + 0.1, 0.7) * (0.55 + 0.45 * max(ring_hot, ramp(t, self.t_ring, 0.5) * 0.6))
        self.frame_ring(img, t, ring_a, ring_hot)

        # arrows capture -> ring -> scorer
        aa_line(img, [(626, 417), (696, 417)], GREEN, 3, ring_a, arrow=True)
        aa_line(img, [(1224, 417), (1294, 417)], AMBER, 3, ring_a, arrow=True)
        # devctl: capture -> report
        aa_line(img, [(360, 576), (360, 694)], FG, 3, a_rep, arrow=True)
        text(img, 380, 618, "devctl", "mono", 30, BLUE, a_rep)
        # heartbeat scorer -> supervisor
        hb_a = a_sup
        aa_line(img, [(1560, 576), (1560, 694)], BLUE, 2, hb_a * 0.7, dash=6)
        text(img, 1580, 618, "heartbeat", "mono", 30, BLUE, hb_a)
        alive = not (self.t_crash <= t < self.t_restore)
        if alive and t > intro:
            ph = (t * 1.6) % 1.0
            blit(img, dot(14, BLUE), 1560 - 7, 578 + ph * 108 - 7, hb_a * (1 - ph * 0.3))
        # restart pulse
        rp = window(t, self.t_restore - 0.2, self.t_restore + 0.6, 0.15, 0.4)
        if rp > 0.01:
            aa_line(img, [(1540, 694), (1540, 580)], GREEN, 4, rp, arrow=True)
            text(img, 1525, 618, "restart", "mono", 30, GREEN, rp, anchor="r")
        # note
        na = ramp(t, self.t_restore + 0.4, 0.7)
        text(img, 960, 760, "a crashed scorer is a restart,", "ui", 32, FG, na, anchor="c")
        text(img, 960, 802, "not an acquisition outage", "ui", 32, FG, na, anchor="c")
        return img

    def frame_ring(self, img, t, a, hot):
        x0, y0, n, sz, gap = 710, 390, 8, 54, 7
        text(img, 960, 326, "shared-memory frame ring", "ui", 30, FG, a, anchor="c")
        text(img, 960, 466, "POSIX shm \u00b7 seqlock publish", "mono", 28, DIM, a, anchor="c")
        rate = 2.0
        tf = max(0.0, t - 0.6)
        pub = int(tf * rate)
        for i in range(n):
            x = x0 + i * (sz + gap)
            blit(img, panel(sz, sz, 6, (8, 11, 15), FAINT, 2), x, y0, a)
        for j in range(min(pub, n)):
            s = pub - 1 - j
            slot = s % n
            x = x0 + slot * (sz + gap)
            seq = 40 + s
            if seq > 400:
                seq = 400
            fade = 1.0 if j > 0 else ease_out((tf * rate - pub) / 0.4)
            th, msk = embryo_img(seq, seq, 0, sz - 6, a * fade)
            img.paste(th, (x + 3, y0 + 3), msk)
        if pub > 0:
            slot = (pub - 1) % n
            blit(img, panel(sz + 6, sz + 6, 8, None, GREEN, 2), x0 + slot * (sz + gap) - 3, y0 - 3, a)
        # moving packet capture -> ring
        ph = (tf * rate) % 1.0
        if t > 0.6:
            blit(img, dot(12, GREEN), 626 + ph * 64 - 6, 417 - 6, a * (1 - ph))
            alive = not (self.t_crash <= t < self.t_restore)
            if alive:
                ph2 = (tf * 1.0) % 1.0
                blit(img, dot(12, AMBER), 1224 + ph2 * 64 - 6, 417 - 6, a * (1 - ph2))


# 3 ------------------------------------------------------------- setup

class Setup(Scene):
    name, number = "setup", 3

    def __init__(self, *a):
        super().__init__(*a)
        rt = self.ctx["res"].get("rt", {})
        f = self.ctx["facts"]
        self.vcpus = f.get("vcpus") or 2
        self.nstress = f.get("stress") or 6
        prio = f.get("prio") or 20
        period = int(rt.get("period_ms", "100"))
        self.t_cores = self.S(1)
        self.t_diff = self.S(self.find("only thing", len(self.sents) - 1))
        self.rows = [
            ("capture", f"SCHED_FIFO \u00b7 prio {prio}", "SCHED_OTHER", True),
            ("scorer", "SCHED_OTHER", "SCHED_OTHER", False),
            (f"stress \u00d7 {self.nstress}", "SCHED_OTHER", "SCHED_OTHER", False),
            ("period", f"{period} ms", f"{period} ms", False),
            ("deadline miss", f"late > {period / 10:g} ms", f"late > {period / 10:g} ms", False),
        ]
        rng = np.random.default_rng(7)
        self.noise = rng.random((4096, 8))

    def render(self, t):
        img = bg()
        chapter(img, self.number, "the experiment", ramp(t, 0.1, 0.6))
        ta = ramp(t, 0.15, 0.8)
        text(img, 100, 100 + (1 - ta) * 14, "Same binaries \u00b7 same boot \u00b7 same load", "uisb", 56, FG, ta)
        self.cores(img, t, ramp(t, self.t_cores - 0.2, 0.8))
        self.table(img, t)
        return img

    def cores(self, img, t, a):
        if a <= 0.01:
            return
        threads = [("capture", GREEN)] + [("stress", AMBER)] * (self.nstress // 2) + \
                  [("scorer", AMBER)] + [("stress", AMBER)] * (self.nstress - self.nstress // 2)
        per = math.ceil(len(threads) / max(1, self.vcpus))
        cw = (1720 - (self.vcpus - 1) * 40) // self.vcpus
        tick = int(t * 7)
        for ci in range(self.vcpus):
            x = 100 + ci * (cw + 40)
            y = 236
            blit(img, panel(cw, 230, 16, PANEL, FAINT, 2), x, y, a)
            text(img, x + 24, y + 16, f"vCPU {ci}", "mono", 30, DIM, a)
            mine = threads[ci * per:(ci + 1) * per]
            chip_w = (cw - 48 - (len(mine) - 1) * 16) // max(1, len(mine))
            run = int(self.noise[tick % 4096, ci] * len(mine))
            for j, (nm, col) in enumerate(mine):
                cx = x + 24 + j * (chip_w + 16)
                on = (j == run)
                fill = mix(PANEL, col, 0.30 if on else 0.08)
                blit(img, panel(chip_w, 110, 12, fill, mix(PANEL, col, 0.9 if on else 0.45), 2), cx, y + 82, a)
                tc = col if nm != "stress" else (FG if on else DIM)
                text(img, cx + chip_w / 2, y + 106, nm, "uisb", 32, tc, a, anchor="c")
                text(img, cx + chip_w / 2, y + 150, "running" if on else "waiting", "ui", 28,
                     FG if on else DIM, a * (1 if on else 0.8), anchor="c")
        text(img, 102, 178, f"{self.nstress} CPU-hungry threads + capture + scorer, sharing {self.vcpus} vCPUs",
             "ui", 30, DIM, a)

    def table(self, img, t):
        cols = (130, 760, 1310)
        y0 = 520
        ha = ramp(t, self.t_cores, 0.7)
        text(img, cols[1], y0, "rt", "uib", 44, GREEN, ha)
        text(img, cols[2], y0, "nonrt", "uib", 44, RED, ha)
        diff = ramp(t, self.t_diff, 0.6)
        for i, (lab, a_, b_, is_diff) in enumerate(self.rows):
            y = y0 + 80 + i * 74
            ra = ramp(t, self.t_cores + 0.25 + i * 0.18, 0.6)
            if ra <= 0.01:
                continue
            k = ra * (1 - 0.6 * diff) if not is_diff else ra
            if is_diff and diff > 0.01:
                blit(img, glow(1740, 66, 14, AMBER), 90 - 26, y - 14 - 26, diff * 0.7)
                blit(img, panel(1740, 66, 14, mix(BG, AMBER, 0.12), AMBER, 2), 90, y - 14, diff)
                textb(img, 1800, y + 34, "the only difference", "uisb", 30, AMBER, diff, anchor="r")
            aa_line(img, [(100, y + 56), (1820, y + 56)], FAINT, 1, k * 0.7)
            yb = y + 34
            textb(img, cols[0], yb, lab, "uisb", 34, FG, k)
            textb(img, cols[1], yb, a_, "mono", 34, GREEN if is_diff else FG, k)
            textb(img, cols[2], yb, b_, "mono", 34, RED if is_diff else FG, k)


# 4/5 ----------------------------------------------------------- live

class LiveReader:
    """Sequential frame reader for one section of the live recording, sped up by `factor`."""

    def __init__(self, path, start, length, factor, size):
        self.path, self.start, self.length = path, start, length
        self.factor, self.size = factor, size
        self.proc, self.idx, self.last = None, -1, None

    def _open(self, from_idx):
        self.close()
        ss = self.start + from_idx / FPS * self.factor
        remain = max(0.1, self.length - from_idx / FPS * self.factor)
        bw, bh = self.size
        vf = (f"setpts=(PTS-STARTPTS)/{self.factor:.6f},fps={FPS},"
              f"scale={bw}:{bh}:force_original_aspect_ratio=decrease:flags=bicubic,"
              f"pad={bw}:{bh}:(ow-iw)/2:(oh-ih)/2:color=0x05070A")
        cmd = ["ffmpeg", "-v", "error", "-ss", f"{ss:.3f}", "-t", f"{remain:.3f}", "-i", str(self.path),
               "-an", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=10 ** 7)
        self.idx = from_idx - 1

    def get(self, i):
        i = max(0, i)
        if self.proc is None or i < self.idx or i > self.idx + 90:
            self._open(i)
        bw, bh = self.size
        n = bw * bh * 3
        while self.idx < i and self.proc is not None:
            buf = self.proc.stdout.read(n)
            if len(buf) < n:
                self.close()
                break
            self.last = buf
            self.idx += 1
        if self.last is None:
            return Image.new("RGB", self.size, (5, 7, 10))
        return Image.frombytes("RGB", self.size, self.last)

    def close(self):
        if self.proc is not None:
            try:
                self.proc.stdout.close()
                self.proc.kill()
                self.proc.wait()
            except Exception:
                pass
        self.proc = None


class Live(Scene):
    BOX = (80, 112, 1760, 760)       # x, y, w, h of the whole frame incl. header
    HEADER = 58

    def __init__(self, ctx, seg, dur, sents, mode):
        super().__init__(ctx, seg, dur, sents)
        self.mode = mode
        self.name = "live_rt" if mode == "rt" else "live_nonrt"
        self.number = 4 if mode == "rt" else 5
        marks = ctx["marks"]
        a, b = (marks["rt_start"], marks["nonrt_start"]) if mode == "rt" else (marks["nonrt_start"], marks["end"])
        self.src_a, self.src_len = float(a), max(0.1, float(b) - float(a))
        self.factor = max(1.0, self.src_len / dur)
        x, y, w_, h_ = self.BOX
        self.vsize = (w_ - 8, h_ - self.HEADER - 4)
        self.reader = LiveReader(ctx["live"], self.src_a, self.src_len, self.factor, self.vsize)
        rep = ctx["res"].get(mode, {})
        frames, missed = int(rep.get("frames", 0)), int(rep.get("missed", 0))
        period = int(rep.get("period_ms", "100"))
        mx = int(rep.get("latency_max_us", 0))
        dl_us = period * 100
        self.cards = [
            ("run", "SCHED_FIFO" if mode == "rt" else "SCHED_OTHER", GREEN if mode == "rt" else RED),
            ("missed deadlines", f"{missed} / {frames}", GREEN if missed == 0 else RED),
            ("worst wake-up latency", fmt_ms_spoken(mx), GREEN if mx <= dl_us else RED),
        ]
        if mode == "rt":
            self.cards.append(("scorer restarts", str(int(rep.get("restarts", 0))), BLUE))
        n = len(self.sents)
        if mode == "rt":
            idx = [0, self.find("frames", 1), self.find("misses", 2), self.find("latency", 3),
                   self.find("brings it back", n - 1)]
            self.reveal = [self.S(0) + 0.6] + [self.S(i) for i in idx[1:]]
            # restarts card shows when the supervisor is mentioned, or 70% in
            self.reveal[4] = min(self.reveal[4], self.dur * 0.85) if n > 1 else self.dur * 0.7
        else:
            i_m = self.find("miss", n - 1)
            self.reveal = [self.S(0) + 0.3, self.S(i_m), self.S(i_m) + 0.5 * (self.E(i_m) - self.S(i_m))]
        for i in range(len(self.reveal)):
            if i > 0:
                self.reveal[i] = max(self.reveal[i], self.reveal[i - 1] + 0.25)
        self.reveal = [min(r, self.dur - 1.5) for r in self.reveal]

    def render(self, t):
        img = bg()
        title = "live \u00b7 real-time run" if self.mode == "rt" else "live \u00b7 control run"
        chapter(img, self.number, title, ramp(t, 0.1, 0.6))
        x, y, w_, h_ = self.BOX
        blit(img, panel(w_, h_, 14, (5, 7, 10), FAINT, 2), x, y)
        hd = self.HEADER
        blit(img, panel(w_ - 4, hd, 12, (22, 28, 37), None, 0), x + 2, y + 2)
        pulse = 0.55 + 0.45 * math.cos(t * 2 * math.pi * 0.8)
        blit(img, dot(18, RED), x + 26, y + hd / 2 - 9, pulse)
        text(img, x + 58, y + 13, "LIVE", "uib", 30, RED)
        text(img, x + 132, y + 13, "QEMU serial console  \u00b7  QNX 8.0  (unedited)", "uisb", 30, FG)
        src = self.src_a + clamp01(t / self.dur) * self.dur * self.factor
        src = min(src, self.src_a + self.src_len)
        right = f"source {mmss(src, True)}"
        text(img, x + w_ - 200, y + 15, right, "mono", 28, DIM, anchor="r")
        spd = f"{self.factor:.1f}\u00d7"
        blit(img, panel(150, 42, 10, mix(BG, AMBER, 0.18), AMBER, 2), x + w_ - 172, y + 8)
        text(img, x + w_ - 97, y + 12, spd, "monob", 30, AMBER, anchor="c")
        fi = int(round(clamp01(t / self.dur) * (self.dur * FPS - 1)))
        frame = self.reader.get(fi)
        img.paste(frame, (x + 4, y + hd + 2))
        self.lower_third(img, t)
        return img

    def lower_third(self, img, t):
        n = len(self.cards)
        gap = 24
        cw = (1760 - (n - 1) * gap) // n
        y = 900
        for i, (lab, val, col) in enumerate(self.cards):
            a = ramp(t, self.reveal[i], 0.55)
            if a <= 0.01:
                continue
            cx = 80 + i * (cw + gap)
            dy = (1 - a) * 22
            blit(img, panel(cw, 140, 14, PANEL, mix(PANEL, col, 0.55), 2), cx, y + dy, a)
            blit(img, panel(6, 100, 3, col, None, 0), cx + 18, y + 20 + dy, a)
            text(img, cx + 42, y + 18 + dy, lab, "ui", 28, DIM, a)
            text(img, cx + 42, y + 58 + dy, val, "monob", 52, col, a)

    def close(self):
        self.reader.close()


# 6 ------------------------------------------------------------- chart

class Chart(Scene):
    name, number = "chart", 6

    def __init__(self, *a):
        super().__init__(*a)
        ch = Image.open(OUT / "jitter.png").convert("RGB")
        cw = 1180
        chh = int(ch.height * cw / ch.width)
        self.chart = ch.resize((cw, chh), Image.LANCZOS)
        self.card = panel(cw + 40, chh + 40, 16, (246, 247, 249), None, 0)
        res = self.ctx["res"]
        self.rt, self.nrt = res.get("rt", {}), res.get("nonrt", {})
        self.t_tick = self.S(self.find("tick", 1))
        self.t_dev = self.S(self.find("shared memory", 2))
        self.t_end_tick = self.t_dev

    def render(self, t):
        img = bg()
        chapter(img, self.number, "the numbers, honestly", ramp(t, 0.1, 0.6))
        ca = ramp(t, 0.15, 0.9)
        cx, cy = 80, 120
        dy = (1 - ca) * 20
        blit(img, self.card, cx, cy + dy, ca)
        m = Image.new("L", self.chart.size, int(255 * ca))
        img.paste(self.chart, (cx + 20, int(cy + 20 + dy)), m)
        text(img, cx, cy + self.card.height + 18,
             "out/jitter.png  \u00b7  per-frame wake-up latency  \u00b7  dashed line = deadline",
             "ui", 28, DIM, ca)
        self.side(img, t)
        return img

    def side(self, img, t):
        x0, x1 = 1350, 1840
        a0 = ramp(t, 0.5, 0.8)
        hot_tick = window(t, self.t_tick, self.t_end_tick)
        hot_dev = ramp(t, self.t_dev, 0.6)
        # timer tick
        tick_rt, tick_n = self.rt.get("tick_us"), self.nrt.get("tick_us")
        if hot_tick > 0.01:
            blit(img, panel(x1 - x0 + 20, 170, 14, mix(BG, AMBER, 0.10), AMBER, 2), x0 - 18, 104, hot_tick)
        text(img, x0, 120, "QNX TIMER TICK", "uisb", 28, AMBER if hot_tick > 0.5 else DIM, a0)
        tk = lambda v: f"{int(v)} \u00b5s"
        tick = tk(tick_rt) if tick_rt == tick_n or not tick_n else f"{tk(tick_rt)} / {tk(tick_n)}"
        text(img, x0, 166, tick, "monob", 52, FG, a0)
        text(img, x0, 228, "the floor of every wake-up", "ui", 28, DIM, a0)
        # latency table
        ya = 310
        c1, c2 = x0 + 196, x0 + 350
        ta = ramp(t, 0.9, 0.8)
        text(img, x0, ya, "WAKE-UP LATENCY", "uisb", 28, DIM, ta)
        text(img, c1, ya + 46, "rt", "uib", 32, GREEN, ta)
        text(img, c2, ya + 46, "nonrt", "uib", 32, RED, ta)
        rows = [("min", "latency_min_us"), ("p99", "latency_p99_us"), ("max", "latency_max_us"),
                ("jitter", "jitter_us")]
        for i, (lab, key) in enumerate(rows):
            y = ya + 100 + i * 54
            ra = ramp(t, 1.1 + i * 0.15, 0.6)
            hl = hot_tick if key == "latency_min_us" else 0
            col = AMBER if hl > 0.5 else FG
            textb(img, x0, y + 34, lab, "ui", 32, col, ra)
            textb(img, c1, y + 34, fmt_us(self.rt.get(key, 0)), "mono", 30, col, ra)
            textb(img, c2, y + 34, fmt_us(self.nrt.get(key, 0)), "mono", 30, col, ra)
        text(img, x0, ya + 100 + 4 * 54, "jitter = max \u2212 min", "ui", 28, DIM, ramp(t, 1.8, 0.6))
        # stats source
        ys = 740
        sa = ramp(t, 1.4, 0.7)
        dev = self.rt.get("devctl_path") == "1" and self.nrt.get("devctl_path") == "1"
        if hot_dev > 0.01:
            blit(img, glow(x1 - x0 + 20, 186, 14, BLUE), x0 - 18 - 26, ys - 18 - 26, hot_dev * 0.6)
            blit(img, panel(x1 - x0 + 20, 186, 14, mix(BG, BLUE, 0.10), BLUE, 2), x0 - 18, ys - 18, hot_dev)
        text(img, x0, ys, "STATS SOURCE", "uisb", 28, BLUE if hot_dev > 0.5 else DIM, sa)
        if dev:
            text(img, x0, ys + 46, "devctl", "monob", 44, BLUE, sa)
            text(img, x0, ys + 108, "/dev/embryo/ctl", "mono", 36, BLUE, sa)
        else:
            text(img, x0, ys + 38, "shared memory", "monob", 40, AMBER, sa)
            text(img, x0, ys + 92, "(devctl fallback)", "mono", 32, AMBER, sa)


# 7 ------------------------------------------------------------- closing

class Closing(Scene):
    name, number = "closing", 7
    SEQ = 95

    def __init__(self, *a):
        super().__init__(*a)
        n = len(self.sents)
        self.t_grow = self.S(self.find("grow", 2))
        self.t_rep = self.S(self.find("reproduces", 3))
        self.t_title = self.S(self.find("EmbryoRT", n - 2))
        self.t_tag = self.S(n - 1)

    def render(self, t):
        img = bg()
        V = 820
        z = 1.0 + 0.06 * clamp01(t / self.dur)
        S = int(V * z) // 2 * 2
        ea = ramp(t, 0.0, 1.2)
        emb, m = embryo_img(self.SEQ, self.SEQ, 0, S, ea)
        img.paste(emb, (90 + (V - S) // 2, 130 + (V - S) // 2), m)
        text(img, 90 + V / 2, 130 + V - 10, f"frame_{self.SEQ:05d}.pgm  \u00b7  {stage_of(self.SEQ)}",
             "mono", 28, DIM, ea * 0.9, anchor="c")
        x0 = 1000
        # phase A
        pa = ramp(t, self.t_grow - 0.1, 0.7) * (1 - ramp(t, self.t_rep - 0.3, 0.5))
        text(img, x0, 330, "Tomorrow's model will be bigger.", "ui", 40, DIM,
             ramp(t, self.S(1) - 0.1, 0.7) * (1 - ramp(t, self.t_rep - 0.3, 0.5)))
        text(img, x0, 420, "The model can grow.", "uisb", 66, FG, pa)
        text(img, x0, 510, "The clock stays honest.", "uisb", 66, GREEN, ramp(t, self.t_grow + 0.9, 0.7) *
             (1 - ramp(t, self.t_rep - 0.3, 0.5)))
        # phase B
        pb = ramp(t, self.t_rep, 0.6) * (1 - ramp(t, self.t_title - 0.3, 0.5))
        if pb > 0.01:
            text(img, x0, 300, "Reproduces from a bare", "uisb", 52, FG, pb)
            text(img, x0, 368, "QNX SDP 8.0 install", "uisb", 52, FG, pb)
            span = max(1.0, self.t_title - self.t_rep - 0.8)
            for i, s in enumerate(["six-step codelab", "self-grading test harness", "MIT licensed"]):
                ca = ramp(t, self.t_rep + 0.6 + i * span / 3.2, 0.5) * pb
                y = 490 + i * 96
                blit(img, panel(560, 74, 14, PANEL, mix(PANEL, BLUE, 0.6), 2), x0, y + (1 - ca) * 14, ca)
                text(img, x0 + 30, y + 15 + (1 - ca) * 14, s, "uisb", 36, FG, ca)
        # phase C: title card
        pc = ramp(t, self.t_title - 0.1, 0.8)
        if pc > 0.01:
            text(img, x0, 300 + (1 - pc) * 16, "EmbryoRT", "uib", 128, FG, pc)
            ta = ramp(t, self.t_tag, 0.8)
            text(img, x0, 480, "The camera keeps its deadline,", "ui", 46, FG, ta)
            text(img, x0, 540, "even when the AI does not.", "ui", 46, AMBER, ramp(t, self.t_tag + 0.9, 0.8))
            ua = ramp(t, self.t_title + 0.6, 0.8)
            text(img, x0, 680, "github.com/Tomiyato/embryort", "mono", 42, BLUE, ua)
            text(img, x0, 744, "QNX 8.0  \u00b7  MIT", "uisb", 34, DIM, ua)
        return img


# ---------------------------------------------------------------- stand-in

def make_standin():
    """A labelled stand-in for the live recording, for layout tests only."""
    d = TMP / "standin"
    d.mkdir(parents=True, exist_ok=True)
    mp4, marks = d / "qemu_live.mp4", d / "marks.json"
    m = {"rt_start": 3.0, "nonrt_start": 63.0, "end": 93.0}
    if mp4.exists() and marks.exists():
        return mp4, marks
    lines = []
    serial = OUT / "serial.log"
    if serial.exists():
        lines = [re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", l).rstrip() for l in
                 serial.read_text(errors="replace").splitlines()]
        lines = [l for l in lines if l.strip()]
    if not lines:
        lines = ["(no serial log)"]
    try:
        cut = next(i for i, l in enumerate(lines) if l.startswith("SCENARIO nonrt"))
    except StopIteration:
        cut = len(lines) // 2
    vw, vh, vfps, total = 1280, 720, 10, 96.0
    f = font("mono", 20)
    fb = font("uib", 40)
    ff = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                           f"{vw}x{vh}", "-r", str(vfps), "-i", "-", "-c:v", "libx264", "-preset",
                           "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p", str(mp4)], stdin=subprocess.PIPE)
    for i in range(int(total * vfps)):
        ts = i / vfps
        if ts < m["nonrt_start"]:
            k = (ts - m["rt_start"]) / (m["nonrt_start"] - m["rt_start"])
            n = int(clamp01(k) * cut)
        else:
            k = (ts - m["nonrt_start"]) / (m["end"] - m["nonrt_start"])
            n = cut + int(clamp01(k) * (len(lines) - cut))
        im = Image.new("RGB", (vw, vh), (0, 0, 0))
        dr = ImageDraw.Draw(im)
        for j, l in enumerate(lines[max(0, n - 29):n]):
            dr.text((12, 8 + j * 24), l[:110], font=f, fill=(190, 190, 190))
        dr.rectangle([vw - 560, vh - 90, vw - 20, vh - 20], fill=(120, 20, 20))
        dr.text((vw - 540, vh - 82), f"STAND-IN  t={ts:5.1f}s", font=fb, fill=(255, 255, 255))
        ff.stdin.write(im.tobytes())
    ff.stdin.close()
    ff.wait()
    marks.write_text(json.dumps(m))
    return mp4, marks


# ---------------------------------------------------------------- film

SCENE_CLASSES = {
    "timelapse": Timelapse, "architecture": Architecture, "setup": Setup,
    "chart": Chart, "closing": Closing,
}


def build(args):
    vo = json.load(open(ROOT / "host" / "voiceover.json", encoding="utf-8"))
    by, _ = load_results()
    facts = load_facts()
    live = Path(args.live) if args.live else OUT / "live" / "qemu_live.mp4"
    marks_p = Path(args.marks) if args.marks else OUT / "live" / "marks.json"
    standin = False
    if not (live.exists() and marks_p.exists()):
        print(f"WARNING: {live} or {marks_p} missing; using a labelled STAND-IN clip", file=sys.stderr)
        live, marks_p = make_standin()
        standin = True
    marks = json.load(open(marks_p, encoding="utf-8"))
    ctx = {"res": by, "facts": facts, "live": live, "marks": marks, "standin": standin}

    rt = by.get("rt", {})
    rt_seg = next((s for s in vo["segments"] if s["scene"] == "live_rt"), None)
    if rt_seg and "zero deadline misses" in rt_seg["text"].lower() and int(rt.get("missed", 0)) != 0:
        print(f"WARNING: 04_rt voiceover says 'Zero deadline misses' but results.json rt missed="
              f"{rt.get('missed')}. The screen shows the real number.", file=sys.stderr)

    scenes = []
    for seg in vo["segments"]:
        mp3 = OUT / "vo" / f"{seg['id']}.mp3"
        d = ffprobe_duration(mp3) if mp3.exists() else None
        if d is None:
            d = EXPECTED_VO.get(seg["id"], 10.0)
            print(f"WARNING: {mp3.name} missing; silent placeholder of {d:.1f} s", file=sys.stderr)
            mp3_ok = None
        else:
            mp3_ok = mp3
        dur = round((d + GAP) * FPS) / FPS
        sents = sentence_times(seg["text"], mp3_ok, d)
        kind = seg["scene"]
        if kind in ("live_rt", "live_nonrt"):
            sc = Live(ctx, seg, dur, sents, "rt" if kind == "live_rt" else "nonrt")
        else:
            sc = SCENE_CLASSES[kind](ctx, seg, dur, sents)
        sc.mp3 = mp3_ok
        sc.vo_len = d
        scenes.append(sc)
    return scenes, ctx


def compose(scenes, offsets, T, total):
    k = max(0, int(np.searchsorted(offsets, T, side="right")) - 1)
    k = min(k, len(scenes) - 1)
    sc = scenes[k]
    t = T - offsets[k]
    img = None
    if k + 1 < len(scenes) and T >= offsets[k + 1] - XFADE / 2:
        a = ease_io((T - (offsets[k + 1] - XFADE / 2)) / XFADE)
        img = Image.blend(sc.render(min(t, sc.dur)), scenes[k + 1].render(0.0), a)
    elif k > 0 and t < XFADE / 2:
        a = ease_io((T - (offsets[k] - XFADE / 2)) / XFADE)
        prev = scenes[k - 1]
        img = Image.blend(prev.render(prev.dur), sc.render(t), a)
    else:
        img = sc.render(t)
    fade = min(clamp01(T / 0.6), clamp01((total - T) / 1.0))
    if fade < 1:
        img = Image.blend(Image.new("RGB", (W, H), (0, 0, 0)), img, ease_io(fade))
    return img


def build_audio(scenes, path):
    cmd = ["ffmpeg", "-y", "-v", "error"]
    parts = []
    for i, sc in enumerate(scenes):
        if sc.mp3 is not None:
            cmd += ["-i", str(sc.mp3)]
        else:
            cmd += ["-f", "lavfi", "-t", f"{sc.vo_len:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        parts.append(f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                     f"adelay={int(LEAD * 1000)}:all=1,apad,atrim=0:{sc.dur:.4f},asetpts=N/SR/TB[a{i}]")
    fc = ";".join(parts) + ";" + "".join(f"[a{i}]" for i in range(len(scenes))) + \
         f"concat=n={len(scenes)}:v=0:a=1[out]"
    cmd += ["-filter_complex", fc, "-map", "[out]", "-c:a", "pcm_s16le", str(path)]
    subprocess.run(cmd, check=True)


def render_video(scenes, out_path, audio_path):
    offsets = np.cumsum([0.0] + [s.dur for s in scenes[:-1]])
    total = float(sum(s.dur for s in scenes))
    nframes = int(round(total * FPS))
    log = open(TMP / "ffmpeg_encode.log", "wb")
    cmd = ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
           "-i", "-", "-i", str(audio_path), "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", str(out_path)]
    ff = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=log)
    t0 = time.time()
    for i in range(nframes):
        T = i / FPS
        ff.stdin.write(compose(scenes, offsets, T, total).tobytes())
        if i % (FPS * 10) == 0:
            el = time.time() - t0
            print(f"  {T:6.1f}/{total:.1f} s  ({el:5.1f} s elapsed)", flush=True)
    ff.stdin.close()
    rc = ff.wait()
    log.close()
    if rc != 0:
        sys.exit(f"ffmpeg failed, see {TMP / 'ffmpeg_encode.log'}")
    return offsets, total


STILL_AT = {"timelapse": 0.66, "architecture": 0.80, "setup": 0.85, "live_rt": 0.92,
            "live_nonrt": 0.85, "chart": 0.80, "closing": 0.93}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(OUT / "embryort-demo-v2.mp4"))
    ap.add_argument("--preview", choices=SCENE_ORDER, help="render one scene to out/film_tmp/<scene>.mp4")
    ap.add_argument("--live", help="override out/live/qemu_live.mp4")
    ap.add_argument("--marks", help="override out/live/marks.json")
    ap.add_argument("--stills", action="store_true",
                    help="after rendering, extract out/film_tmp/still_<scene>.png from the encoded video")
    ap.add_argument("--quick-stills", action="store_true",
                    help="render one PNG per scene directly (no encode), for layout checks")
    ap.add_argument("--still-frac", type=float, help="time fraction for --quick-stills")
    args = ap.parse_args()

    TMP.mkdir(parents=True, exist_ok=True)
    scenes, ctx = build(args)
    by_name = {s.name: s for s in scenes}

    if args.quick_stills:
        for s in scenes:
            fr = args.still_frac if args.still_frac is not None else STILL_AT.get(s.name, 0.7)
            p = TMP / f"still_{s.name}.png"
            s.render(s.dur * fr).save(p)
            print(f"{p}  (t={s.dur * fr:.1f}s)")
        for s in scenes:
            s.close()
        return

    if args.preview:
        sel = [by_name[args.preview]]
        out = TMP / f"{args.preview}.mp4"
    else:
        sel = scenes
        out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    audio = TMP / ("voice_" + (args.preview or "full") + ".wav")
    build_audio(sel, audio)
    t0 = time.time()
    offsets, total = render_video(sel, out, audio)
    for s in scenes:
        s.close()
    print(f"\nvideo: {out}  ({total:.2f} s, rendered in {time.time() - t0:.0f} s)")
    for s, o in zip(sel, offsets):
        print(f"  {s.name:13s} start {o:7.2f}  dur {s.dur:6.2f}  vo {s.vo_len:6.2f}"
              + (f"  speed {s.factor:.2f}x" if isinstance(s, Live) else ""))
    if ctx["standin"]:
        print("NOTE: live scenes used the STAND-IN clip; drop the real recording into out/live/ and re-run.")
    if args.stills:
        for s, o in zip(sel, offsets):
            ts = o + s.dur * STILL_AT.get(s.name, 0.7)
            p = TMP / f"still_{s.name}.png"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.2f}", "-i", str(out),
                            "-frames:v", "1", str(p)], check=True)
            print(f"  still: {p}")


if __name__ == "__main__":
    main()
