"""Command line: python -m r6montage.cli <command> ...

  doctor                      check dependencies
  sync                        read the newest Medal database and print library stats
  analyze <music>             BPM, beats, downbeats and drops of a song
  plan --music F [options]    show which kills would be used and when (no rendering)
  render --music F [options]  render a montage (add --preview for a fast low-res version)
  verify [--sheet KILL_ID]    check Medal kill timestamps against gameplay audio / frames
  serve                       start the local web interface
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _add_render_args(p: argparse.ArgumentParser):
    p.add_argument("--music", required=True)
    p.add_argument("--preset", default="clean_velocity")
    p.add_argument('--seed', type=int, default=0, help='repeatable variation seed')
    p.add_argument('--intensity', type=float, default=1., help='overall effect intensity, 0 to 1.5')
    p.add_argument('--music-start', type=float, default=None, help='song section start in seconds')
    p.add_argument("--duration", type=float, default=45)
    p.add_argument("--vertical", action="store_true")
    p.add_argument("--resolution", default="1080p", choices=["720p", "1080p", "1440p"])
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--min-kills", type=int, default=1)
    p.add_argument("--date-from")
    p.add_argument("--date-to")
    p.add_argument("--operator", action="append", default=[])
    p.add_argument("--map", action="append", default=[])
    p.add_argument("--disable", action="append", default=[], help="effect to turn off (repeatable)")
    p.add_argument("--mic", action="store_true")
    p.add_argument("--discord", action="store_true")
    p.add_argument("--no-game-audio", action="store_true")
    p.add_argument("--title", default="")
    p.add_argument("--preview", action="store_true")
    p.add_argument("--allow-reuse", action="store_true", help="do not avoid kills used in recent montages")
    p.add_argument("--encoder", choices=["auto", "amf", "cpu"])
    p.add_argument("--editing", choices=["smart", "dynamic"], default="smart",
                   help="smart: keep multikill rounds whole (default); dynamic: kills as separate highlights")
    p.add_argument("--max-speed", type=float, help="Smart Sequence: fastest downtime speed (1-8, default 4)")
    p.add_argument("--max-gap", type=float, help="Smart Sequence: max seconds between related kills (default 120)")
    p.add_argument("--no-internal-cuts", action="store_true", help="Smart Sequence: speed up all downtime, never cut")


def _options(a) -> "RenderOptions":
    from .render import RenderOptions
    return RenderOptions(
        music_path=a.music, preset=a.preset, duration=a.duration,
        orientation="vertical" if a.vertical else "horizontal", resolution=a.resolution, fps=a.fps,
        min_kills=a.min_kills, date_from=a.date_from, date_to=a.date_to, operators=a.operator, maps=a.map,
        effects={k: False for k in a.disable},
        audio={"game": not a.no_game_audio, "mic": a.mic, "discord": a.discord},
        mode="preview" if a.preview else "final", avoid_used=not a.allow_reuse, title=a.title, encoder=a.encoder,
        seed=a.seed, intensity=a.intensity, music_start=a.music_start, editing_mode=a.editing,
        sequence={k: v for k, v in (("max_speed", a.max_speed), ("max_gap_s", a.max_gap),
                                    ("allow_internal_cuts", False if a.no_internal_cuts else None)) if v is not None},
    )


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="r6montage", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor")
    sub.add_parser("sync")
    an = sub.add_parser("analyze")
    an.add_argument("music")
    pl = sub.add_parser("plan")
    _add_render_args(pl)
    rd = sub.add_parser("render")
    _add_render_args(rd)
    vf = sub.add_parser("verify")
    vf.add_argument("--sheet", help="kill id for a frame contact sheet")
    sv = sub.add_parser("serve")
    sv.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "doctor":
        from .tools import doctor
        ok = True
        for c in doctor():
            mark = "OK " if c["ok"] else ("ERR" if c["required"] else "-- ")
            ok &= c["ok"] or not c["required"]
            print(f"[{mark}] {c['name']}: {c['detail']}")
        return 0 if ok else 1
    if a.cmd == "sync":
        from . import library, medal
        doc = medal.load_clip_document(force=True)
        stats = library.library_stats(library.build_kills(doc))
        print(json.dumps({"database": doc["source_database"], **doc["summary"], "library": stats}, indent=1,
                         ensure_ascii=False))
        return 0
    if a.cmd == "analyze":
        from . import music
        r = music.analyze(a.music)
        print(json.dumps({k: r[k] for k in ("name", "duration", "bpm", "drops")} |
                         {"beats": len(r["beats"]), "first_downbeats": r["downbeats"][:4]}, indent=1))
        return 0
    if a.cmd == "plan":
        from .render import Progress, plan
        p = Progress()
        res = plan(_options(a), p)
        tl = res["timeline"]
        print("\n".join(p.log_lines))
        for s in tl.segments:
            print(f"{s.cut_in / tl.fps:6.2f}s  impact {s.impact_frame / tl.fps:6.2f}s  {s.transition_in['type']:8s} "
                  f"streak {s.shot['streak']}  hs {s.shot['headshots']}  {s.shot['operator']} / {s.shot['map']}  "
                  f"{s.shot['date']}  score {s.shot['score']}")
        return 0
    if a.cmd == "render":
        from .render import Progress, render
        last = {"pct": -10}

        def show(p):
            if p.percent - last["pct"] >= 5 or p.stage in ("validate",):
                last["pct"] = p.percent
                print(f"[{p.percent:5.1f}%] {p.stage}: {p.message}", flush=True)
        result = render(_options(a), Progress(show))
        print(json.dumps({k: result[k] for k in ("output", "render_seconds", "validation", "audio")}, indent=1))
        return 0 if result["validation"]["ok"] else 2
    if a.cmd == "verify":
        from . import config, library, medal, verify
        kills = library.build_kills(medal.load_clip_document())
        if a.sheet:
            kill = next(k for k in kills if k.kill_id == a.sheet)
            out = config.cache_dir(config.load_settings(), "verify") / f"sheet_{a.sheet}.jpg"
            print(verify.contact_sheet(kill, out))
            return 0
        rep = verify.audio_report(kills, progress=lambda i, n: print(f"\r{i}/{n}", end="", flush=True))
        print()
        print(json.dumps(rep["summary"], indent=1))
        return 0
    if a.cmd == "serve":
        from .server import serve
        serve(open_browser=not a.no_browser)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
