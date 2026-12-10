"""Render short isolated-effect samples of one kill for before/after comparison.

    python tools/effect_samples.py --tag baseline
    python tools/effect_samples.py --tag v2 --variants none,shake,all

Each variant renders the same shot (the best ace/4K, chosen deterministically) with only the
listed effects enabled, into cache/lab/<tag>/. Clip-usage history is left untouched, and a
contact sheet of the frames around the kill is written next to each video.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from r6montage import render, tools  # noqa: E402
from r6montage.config import load_settings  # noqa: E402

ISOLATED = ["speed_ramp", "shake", "zoom", "flash", "motion_blur", "freeze"]
ALWAYS = {"color_grade": True, "transitions": True, "beat_sync": True}


def effects_for(variant: str) -> dict:
    fx = {k: False for k in render.EFFECT_KEYS}
    fx.update(ALWAYS)
    fx["overlays"] = False
    if variant == "all":
        fx.update({k: True for k in ISOLATED})
    elif variant != "none":
        for k in variant.split("+"):
            fx[k] = True
    return fx


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--variants", default="none," + ",".join(ISOLATED) + ",all")
    ap.add_argument("--music", default=str(ROOT / "music" / "test_track_140bpm.wav"))
    ap.add_argument("--preset", default="aggressive_velocity")
    ap.add_argument("--duration", type=float, default=7.0)
    ap.add_argument("--min-kills", type=int, default=5)
    ap.add_argument("--mode", default="final", choices=["final", "preview"])
    args = ap.parse_args()

    settings = load_settings()
    out_dir = ROOT / "cache" / "lab" / args.tag
    out_dir.mkdir(parents=True, exist_ok=True)
    settings["output_dir"] = str(out_dir)
    hist = ROOT / "cache" / "history" / "used_kills.json"
    hist_backup = hist.read_bytes() if hist.exists() else None
    report = {}
    try:
        for variant in args.variants.split(","):
            opts = render.RenderOptions(music_path=args.music, preset=args.preset, duration=args.duration,
                                        min_kills=args.min_kills, effects=effects_for(variant), mode=args.mode,
                                        avoid_used=False, title="")
            t0 = time.time()
            res = render.render(opts, render.Progress(), settings)
            out = Path(res["output"])
            final = out_dir / f"{variant}.mp4"
            final.unlink(missing_ok=True)
            out.replace(final)
            side = out.with_suffix(".json")
            if side.exists():
                side.replace(out_dir / f"{variant}.json")
            shot = res["shots"][0]
            first = res["shots"]
            imp = [s["impact"] for s in first]
            sheet = out_dir / f"{variant}_sheet.jpg"
            lo = max(imp[0] - 12, 0)
            sel = "+".join(f"eq(n\\,{n})" for n in range(lo, lo + 24, 2))
            tools.run([tools.ffmpeg(), "-v", "error", "-y", "-i", str(final), "-vf",
                       f"select='{sel}',scale=480:-1,tile=4x3:padding=2", "-frames:v", "1", str(sheet)])
            report[variant] = {"seconds": round(time.time() - t0, 1), "impacts": imp, "valid": res["validation"]["ok"],
                               "shot": {k: shot[k] for k in ("streak", "operator", "map")}}
            print(variant, report[variant], flush=True)
    finally:
        if hist_backup is None:
            hist.unlink(missing_ok=True)
        else:
            hist.write_bytes(hist_backup)
    (out_dir / "report.json").write_text(json.dumps(report, indent=1))
    shutil.rmtree(out_dir / "__unused__", ignore_errors=True)


if __name__ == "__main__":
    main()
