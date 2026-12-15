#!/usr/bin/env python3
"""
Render the demo voiceover with ElevenLabs (Eleven v4, audio tags).

Reads host/voiceover.json, fills {PLACEHOLDERS} from out/results.json,
writes one MP3 per segment to out/vo/. Needs ELEVENLABS_API_KEY in the
environment or in a .env file at the repository root (never committed).

    python host/tts.py                 # all segments
    python host/tts.py 01_hook 02_arch # only these
"""

import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def api_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY")
    env = os.path.join(ROOT, ".env")
    if not key and os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("ELEVENLABS_API_KEY="):
                key = line.split("=", 1)[1].strip()
    if not key:
        sys.exit("ELEVENLABS_API_KEY not set (env or .env)")
    return key


def numbers() -> dict:
    path = os.path.join(ROOT, "out", "results.json")
    if not os.path.exists(path):
        return {}
    data = json.load(open(path))
    by = {r["mode"]: r for r in data["reports"]}
    rt, nrt = by.get("rt", {}), by.get("nonrt", {})

    def ms(us):
        v = int(us) / 1000.0
        return f"{v:.1f}" if v < 10 else f"{v:.0f}"

    return {
        "RT_FRAMES": rt.get("frames", ""),
        "RT_MAX_MS": ms(rt.get("latency_max_us", "0")),
        "NONRT_FRAMES": nrt.get("frames", ""),
        "NONRT_MISSED": nrt.get("missed", ""),
        "NONRT_MAX_MS": ms(nrt.get("latency_max_us", "0")),
    }


def main() -> int:
    cfg = json.load(open(os.path.join(ROOT, "host", "voiceover.json"), encoding="utf-8"))
    want = set(sys.argv[1:])
    nums = numbers()
    key = api_key()
    out = os.path.join(ROOT, "out", "vo")
    os.makedirs(out, exist_ok=True)

    for seg in cfg["segments"]:
        if want and seg["id"] not in want:
            continue
        text = seg["text"]
        for k, v in nums.items():
            text = text.replace("{" + k + "}", str(v))
        if "{" in text:
            sys.exit(f"{seg['id']}: unfilled placeholder in: {text}")
        body = json.dumps({"text": text, "model_id": cfg["model_id"]}).encode()
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{cfg['voice_id']}"
            "?output_format=mp3_44100_128",
            data=body,
            headers={"xi-api-key": key, "Content-Type": "application/json",
                     "Accept": "audio/mpeg"})
        audio = urllib.request.urlopen(req, timeout=180).read()
        path = os.path.join(out, seg["id"] + ".mp3")
        open(path, "wb").write(audio)
        print(f"{seg['id']}: {len(audio)} bytes -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
