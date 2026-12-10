"""Throughput benchmark of the V2 segment renderer with 1/2/3 parallel workers.

    python tools/bench_engine.py [--preset aggressive_velocity] [--shots 6]

Renders the first N shots of a planned montage into a throw-away folder (no cache hits) and
reports frames per second for the whole pipeline (decode -> effects -> encode + audio)."""

import argparse
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from r6montage import render, tools  # noqa: E402
from r6montage.config import load_settings  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preset", default="aggressive_velocity")
    ap.add_argument("--music", default=str(ROOT / "music" / "test_track_140bpm.wav"))
    ap.add_argument("--shots", type=int, default=6)
    ap.add_argument("--workers", default="1,2,3")
    args = ap.parse_args()
    settings = load_settings()
    opts = render.RenderOptions(music_path=args.music, preset=args.preset, duration=40, mode="final")
    planned = render.plan(opts, render.Progress(), settings)
    tl, preset = planned["timeline"], planned["preset"]
    render.annotate_music(tl, planned["analysis"])
    segs = tl.segments[:args.shots]
    frames = sum(s.frames for s in segs)
    encoder = tools.pick_encoder(settings.get("encoder", "auto"))
    print(f"{len(segs)} shots, {frames} frames, encoder {encoder}, preset {args.preset}")
    for k in [int(x) for x in args.workers.split(",")]:
        work = Path(tempfile.mkdtemp(prefix="r6bench_"))
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=k) as pool:
            list(pool.map(lambda s: render.render_segment(s, opts=opts, preset=preset, tl=tl, encoder=encoder,
                                                          work=work), segs))
        dt = time.time() - t0
        print(f"workers={k}: {dt:6.1f} s  ->  {frames / dt:5.1f} fps")
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
