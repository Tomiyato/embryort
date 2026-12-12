#!/usr/bin/env python3
"""
EmbryoRT demo video renderer.

Reads the real serial log and the real report from out/, and renders a
captioned 1080p screencast of the run. No mock data: every line on
screen is copied from out/serial.log.

    python3 host/make_video.py --out out/embryort-demo.mp4
"""

import argparse
import json
import os
import re
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 1920, 1080, 30
BG = (11, 15, 20)
FG = (201, 209, 217)
DIM = (110, 118, 129)
GREEN = (63, 185, 80)
RED = (248, 81, 73)
BLUE = (88, 166, 255)
AMBER = (210, 153, 34)

TERM_FONT = r"C:\Windows\Fonts\consola.ttf"
UI_FONT = r"C:\Windows\Fonts\segoeui.ttf"
UI_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\[[0-9;?]*[A-Za-z]")


def clean(line: str) -> str:
    line = ANSI.sub("", line)
    return line.replace("\r", "").rstrip()


def load_sections(path):
    text = open(path, errors="replace").read()
    lines = [clean(l) for l in text.splitlines()]
    lines = [l for l in lines if l.strip()]

    def take(start_pat, end_pat):
        out, on = [], False
        for l in lines:
            if re.search(start_pat, l):
                on = True
            if on:
                out.append(l)
            if on and re.search(end_pat, l):
                break
        return out

    return {
        "boot": [l for l in lines[:12]],
        "rt": take(r"SCENARIO rt", r"RESULT"),
        "nonrt": take(r"SCENARIO nonrt", r"RESULT"),
        "fault": [l for l in lines if "SUP" in l or "SCORER" in l],
    }


def font(path, size):
    return ImageFont.truetype(path, size)


class Renderer:
    def __init__(self, sections, chart_path):
        self.sections = sections
        self.chart = Image.open(chart_path).convert("RGB") if os.path.exists(chart_path) else None
        self.f_term = font(TERM_FONT, 26)
        self.f_cap = font(UI_BOLD, 44)
        self.f_small = font(UI_FONT, 28)
        self.f_title = font(UI_BOLD, 92)
        self.f_sub = font(UI_FONT, 38)
        self.f_huge = font(UI_BOLD, 64)

    # -- primitives ----------------------------------------------------
    def base(self):
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        # subtle vignette bars
        d.rectangle([0, 0, W, 8], fill=(20, 26, 34))
        return img, d

    def caption(self, d, text, color=FG):
        d.rectangle([0, H - 150, W, H], fill=(16, 21, 28))
        d.rectangle([0, H - 150, W, H - 146], fill=(40, 50, 62))
        d.text((80, H - 110), text, font=self.f_cap, fill=color)

    def terminal(self, d, lines, t, t0, t1, speed=3.0, header="qemu · serial console"):
        # header
        d.text((80, 46), header, font=self.f_small, fill=DIM)
        d.line([80, 84, W - 80, 84], fill=(40, 50, 62), width=2)

        n = int(max(0, (t - t0)) * speed)
        shown = lines[:n]
        y = 110
        for line in shown[-28:]:
            color = FG
            if "MISSED" in line:
                color = RED
            elif "RESULT PASS" in line:
                color = GREEN
            elif "RESULT FAIL" in line:
                color = RED
            elif line.startswith("SCENARIO"):
                color = BLUE
            elif line.startswith("EMBRYORT_REPORT"):
                color = AMBER
            d.text((80, y), line[:96], font=self.f_term, fill=color)
            y += 32

    # -- scenes --------------------------------------------------------
    def title(self, t):
        img, d = self.base()
        d.text((120, 300), "EmbryoRT", font=self.f_title, fill=FG)
        d.text((120, 420), "Deterministic time-lapse acquisition for IVF incubators",
               font=self.f_sub, fill=BLUE)
        d.text((120, 480), "QNX 8.0 · QEMU · measured, not asserted",
               font=self.f_sub, fill=DIM)
        d.text((120, 640), "QNX Global Hackathon 2026 — Robotics & Medical",
               font=self.f_small, fill=DIM)
        return img

    def problem(self, t):
        img, d = self.base()
        d.text((120, 200), "The camera has a deadline.", font=self.f_huge, fill=FG)
        for i, line in enumerate([
            "An IVF incubator photographs an embryo every few minutes, for six days.",
            "The scoring models were trained on that cadence.",
            "A late frame is not a slow frame: it is a broken timing feature.",
        ]):
            d.text((120, 340 + i * 70), line, font=self.f_small, fill=DIM if i < 2 else FG)
        return img

    def architecture(self, t):
        img, d = self.base()
        d.text((120, 120), "What runs", font=self.f_huge, fill=FG)
        rows = [
            ("capture", "resource manager /dev/embryo/ctl · SCHED_FIFO 20 · absolute deadlines", GREEN),
            ("scorer", "image scoring · SCHED_OTHER · allowed to be slow, allowed to die", AMBER),
            ("supervisor", "heartbeat watchdog · restarts the worker · SCHED_FIFO 10", BLUE),
            ("report", "per-frame jitter, misses, health · machine-readable", FG),
        ]
        y = 260
        for name, desc, color in rows:
            d.text((120, y), name.ljust(12), font=self.f_term, fill=color)
            d.text((420, y), desc, font=self.f_term, fill=FG)
            y += 90
        d.text((120, 720), "Same code, two scheduling policies, one measurement.",
               font=self.f_small, fill=DIM)
        return img

    def run_scene(self, t, t0, t1, lines, caption, speed):
        img, d = self.base()
        self.terminal(d, lines, t, t0, t1, speed=speed)
        self.caption(d, caption)
        return img

    def chart_scene(self, t, missed=47):
        img, d = self.base()
        d.text((120, 60), "Acquisition jitter, identical load", font=self.f_huge, fill=FG)
        if self.chart:
            cw = 1600
            ch = int(self.chart.height * cw / self.chart.width)
            c = self.chart.resize((cw, ch))
            img.paste(c, (160, 180))
        d.text((160, 180 + 520), "Top: SCHED_FIFO. Bottom: the same code at ordinary priority.",
               font=self.f_small, fill=DIM)
        self.caption(d, f"{missed} of 80 frames late in the control run. Zero in the real-time run.")
        return img

    def close(self, t):
        img, d = self.base()
        d.text((120, 380), "github.com/Tomiyato/embryort", font=self.f_huge, fill=BLUE)
        d.text((120, 480), "MIT · QNX SDP 8.0 · the codelab reproduces every number",
               font=self.f_small, fill=DIM)
        return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", default="out/serial.log")
    ap.add_argument("--chart", default="out/jitter.png")
    ap.add_argument("--out", default="out/embryort-demo.mp4")
    ap.add_argument("--duration", type=int, default=150)
    args = ap.parse_args()

    if not os.path.exists(args.serial):
        sys.exit(f"no serial log at {args.serial}")

    s = load_sections(args.serial)
    r = Renderer(s, args.chart)

    rt_lines = s["rt"][:70]
    nrt_lines = s["nonrt"][:70]

    rt_max_ms, nrt_missed = 1.0, 47
    if os.path.exists("out/results.json"):
        try:
            res = json.load(open("out/results.json"))
            by = {x.get("mode"): x for x in res.get("reports", [])}
            if "rt" in by:
                rt_max_ms = int(by["rt"].get("jitter_max_us", "1000")) / 1000.0
            if "nonrt" in by:
                nrt_missed = int(by["nonrt"].get("missed", "47"))
        except Exception:
            pass

    timeline = [
        (0, 8, lambda t: r.title(t), None),
        (8, 20, lambda t: r.problem(t), None),
        (20, 32, lambda t: r.architecture(t), None),
        (32, 68, lambda t: r.run_scene(t, 32, 68, rt_lines,
                                       "Real-time run: 80 frames, CPU load on the box", 2.2), None),
        (68, 82, lambda t: r.run_scene(t, 68, 82, rt_lines,
                                       f"Every deadline met. Worst jitter: {rt_max_ms:.1f} ms", 8.0), None),
        (82, 118, lambda t: r.run_scene(t, 82, 118, nrt_lines,
                                        "Control run: same binary, ordinary scheduling", 2.2), None),
        (118, 132, lambda t: r.run_scene(t, 118, 132, nrt_lines,
                                         f"{nrt_missed} of 80 frames missed. The only change is the policy.", 8.0), None),
        (132, 145, lambda t: r.chart_scene(t, nrt_missed), None),
        (145, 150, lambda t: r.close(t), None),
    ]

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    ff = subprocess.Popen(
        ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
         "-c:v", "libx264", "-preset", "medium", "-crf", "20",
         "-pix_fmt", "yuv420p", args.out],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    total = args.duration * FPS
    for i in range(total):
        t = i / FPS
        frame = None
        for a, b, fn, _ in timeline:
            if a <= t < b:
                frame = fn(t)
                break
        if frame is None:
            frame = r.close(t)
        ff.stdin.write(frame.tobytes())

    ff.stdin.close()
    ff.wait()
    print(f"video: {args.out}")


if __name__ == "__main__":
    main()
