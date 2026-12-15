#!/usr/bin/env python3
"""
EmbryoRT chart: per-frame jitter for both scenarios.

Reads out/serial.log, splits it at the scenario banners and draws the
acquisition jitter as a timeline. The deadline line is 10% of the
period: frames above it are counted as misses by the report.

Matplotlib is optional. Without it the script prints the series as text
so the harness still works on a bare machine.
"""

import argparse
import os
import re
import sys

CAP_RE = re.compile(r"CAP seq=(\d+) jitter_us=(-?\d+)")


def parse(path):
    with open(path, "r", errors="replace") as fh:
        text = fh.read()

    parts = text.split("SCENARIO ")
    series = {}
    for part in parts[1:]:
        mode = part.split(":", 1)[0].strip()
        pts = [(int(a), int(b)) for a, b in CAP_RE.findall(part)]
        if pts:
            series[mode] = pts
    return series


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", default="out/serial.log")
    ap.add_argument("--out", default="out/jitter.png")
    ap.add_argument("--period-ms", type=int, default=100)
    args = ap.parse_args()

    if not os.path.exists(args.serial):
        sys.exit(f"no serial log at {args.serial}")

    series = parse(args.serial)
    if not series:
        sys.exit("no CAP lines in the serial log")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        for mode, pts in series.items():
            vals = [v for _, v in pts]
            print(f"{mode}: n={len(vals)} max={max(vals)}us "
                  f"mean={sum(vals) // len(vals)}us")
        print("(matplotlib not installed, skipped the image)")
        return

    fig, axes = plt.subplots(2, 1, figsize=(12, 7), sharex=True)
    deadline_us = args.period_ms * 1000 * 0.1

    for ax, mode in zip(axes, ["rt", "nonrt"]):
        pts = series.get(mode)
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        color = "#1a7f37" if mode == "rt" else "#b42318"
        ax.plot(xs, ys, color=color, linewidth=1.2)
        ax.axhline(deadline_us, color="#666", linestyle="--", linewidth=1)
        ax.set_ylabel("wake-up latency, us")
        ax.set_title(
            f"{'real-time (SCHED_FIFO)' if mode == 'rt' else 'non-real-time (SCHED_OTHER)'}"
            f"  -  max {max(ys)} us, misses {sum(1 for y in ys if y > deadline_us)}"
        )
        ax.grid(alpha=0.25)
        ax.set_ylim(bottom=min(0, min(ys)))

    axes[-1].set_xlabel("frame index")
    fig.suptitle("EmbryoRT acquisition jitter, identical load, "
                 "deadline 10% of period")
    fig.tight_layout()
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    fig.savefig(args.out, dpi=140)
    print(f"chart: {args.out}")


if __name__ == "__main__":
    main()
