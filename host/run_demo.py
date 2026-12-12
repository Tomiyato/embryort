#!/usr/bin/env python3
"""
EmbryoRT host harness.

Boots the QNX image in QEMU, waits for the demo script to finish, parses
the machine-readable report and decides whether the run passed.

This is deliberately dependency-free so it runs on a fresh machine, in
CI, or inside the codelab. Chart rendering is optional and lives in
chart.py.

Usage:
    python3 host/run_demo.py --ifs images/embryort.ifs
    python3 host/run_demo.py --ifs images/embryort.ifs --keep-serial
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

DONE_MARKER = "DEMO_COMPLETE"
REPORT_START = "EMBRYORT_REPORT"


def qemu_binary() -> str:
    for name in ("qemu-system-x86_64", "qemu-system-x86_64.exe"):
        path = shutil.which(name)
        if path:
            return path
    sys.exit("qemu-system-x86_64 not found in PATH")


def boot(ifs: str, serial_path: str, timeout_s: int) -> str:
    cmd = [
        qemu_binary(),
        "-m", "768",
        "-smp", "2",
        "-display", "none",
        "-serial", f"file:{serial_path}",
        "-kernel", ifs,
        "-no-reboot",
    ]
    if os.name != "nt":
        if os.path.exists("/dev/kvm") and os.access("/dev/kvm", os.R_OK | os.W_OK):
            cmd += ["-accel", "kvm", "-cpu", "host"]
        else:
            cmd += ["-cpu", "max"]

    print("[harness] " + " ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)

    deadline = time.time() + timeout_s
    text = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.5)
        try:
            with open(serial_path, "r", errors="replace") as fh:
                text = fh.read()
        except FileNotFoundError:
            continue
        if DONE_MARKER in text:
            break

    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    if not text:
        with open(serial_path, "r", errors="replace") as fh:
            text = fh.read()
    return text


def parse_reports(text: str):
    blocks = []
    for chunk in text.split(REPORT_START)[1:]:
        block = {}
        for line in chunk.splitlines():
            line = line.strip()
            if line.startswith("RESULT "):
                block["result"] = line.split()[1]
                break
            if "=" in line and not line.startswith("==="):
                k, _, v = line.partition("=")
                if re.fullmatch(r"[a-z0-9_]+", k):
                    block[k] = v
        if block:
            blocks.append(block)
    return blocks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ifs", required=True)
    ap.add_argument("--out", default="out")
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--keep-serial", action="store_true")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    serial_path = os.path.join(args.out, "serial.log")

    text = boot(args.ifs, serial_path, args.timeout)
    if DONE_MARKER not in text:
        print("[harness] demo did not finish; last 40 lines:")
        print("\n".join(text.splitlines()[-40:]))
        return 2

    reports = parse_reports(text)
    if not reports:
        print("[harness] no report found")
        return 3

    by_mode = {r.get("mode"): r for r in reports}
    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "reports": reports,
        "checks": [],
        "passed": True,
    }

    rt = by_mode.get("rt")
    nonrt = by_mode.get("nonrt")

    if rt:
        ok = rt.get("missed") == "0"
        summary["checks"].append({
            "name": "rt zero deadline misses under load",
            "ok": ok,
            "detail": f"missed={rt.get('missed')}",
        })
        summary["passed"] &= ok

    if rt and nonrt:
        try:
            rt_j = int(rt.get("jitter_max_us", "0"))
            nrt_j = int(nonrt.get("jitter_max_us", "0"))
            ratio = (nrt_j / rt_j) if rt_j else None
            ok = ratio is not None and ratio >= 2.0
            summary["checks"].append({
                "name": "rt jitter at least 2x lower than non-rt",
                "ok": ok,
                "detail": f"rt_max={rt_j}us nonrt_max={nrt_j}us",
            })
            summary["passed"] &= ok
        except ValueError:
            pass

    if rt and int(rt.get("restarts", "0")) > 0:
        ok = int(rt.get("scorer_runs", "0")) > 0
        summary["checks"].append({
            "name": "scorer restarted and kept scoring",
            "ok": ok,
            "detail": f"restarts={rt.get('restarts')} runs={rt.get('scorer_runs')}",
        })
        summary["passed"] &= ok

    with open(os.path.join(args.out, "results.json"), "w") as fh:
        json.dump(summary, fh, indent=2)

    chart = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chart.py")
    if os.path.exists(chart):
        period = (by_mode.get("rt") or {}).get("period_ms", "100")
        subprocess.run([sys.executable, chart,
                        "--serial", serial_path,
                        "--period-ms", str(period),
                        "--out", os.path.join(args.out, "jitter.png")],
                       check=False)

    print()
    for r in reports:
        print(f"[{r.get('mode')}] frames={r.get('frames')} "
              f"missed={r.get('missed')} jitter_max={r.get('jitter_max_us')}us "
              f"p99={r.get('jitter_p99_us')}us result={r.get('result')}")
    for c in summary["checks"]:
        print(("PASS  " if c["ok"] else "FAIL  ") + c["name"] + " - " + c["detail"])

    print("\nOVERALL:", "PASS" if summary["passed"] else "FAIL")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
