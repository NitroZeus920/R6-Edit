"""Montage graphics (multikill badges, headshot tags, title card).

Primary path: generate a HyperFrames composition and render it locally to a transparent
video with the pinned CLI in node_modules. Fallback (no Node/HyperFrames): FFmpeg drawtext.
Both are generated from the timeline: nothing is designed by hand per video.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import tools
from .timeline import Timeline

BADGE_LEN = 1.25
TITLE_LEN = 2.6


def overlay_events(timeline: Timeline, style: dict) -> list[dict]:
    events = []
    last_t = -9.0
    for b in timeline.badges:
        # Never stack two badges: keep the later, bigger one.
        if events and b["t"] - last_t < 0.6:
            events.pop()
        events.append({"t": max(b["t"] - 0.03, 0), "label": b["label"],
                       "headshot": b["headshot"] and style.get("show_headshots", True), "streak": b["streak"]})
        last_t = b["t"]
    return [e for e in events if e["t"] < timeline.duration - 0.3]


def _fit(e: dict, duration: float) -> float:
    return max(min(BADGE_LEN, duration - e["t"] - 0.05), 0.2)


# ----------------------------------------------------------------------------- HyperFrames

def composition_html(timeline: Timeline, style: dict, title: str) -> str:
    w, h, dur = timeline.width, timeline.height, timeline.duration
    vertical = h > w
    scale = min(w, h) / 1080
    accent = style.get("accent", "#ff3b3b")
    text = style.get("text", "#ffffff")
    font = style.get("font", "Archivo Black")
    kind = style.get("badge", "slam")
    events = overlay_events(timeline, style)
    items, tweens = [], []
    for i, e in enumerate(events):
        d = _fit(e, dur)
        label = html.escape(e["label"] or "")
        big = f'<div class="big" id="b{i}-big">{label}</div>' if label else ""
        hs = '<div class="hs" id="b{i}-hs">HEADSHOT</div>'.format(i=i) if e["headshot"] else ""
        items.append(f'<div id="b{i}" class="clip badge" data-start="{e["t"]:.3f}" data-duration="{d:.3f}" '
                     f'data-track-index="1"><div class="inner" id="b{i}-in">{big}{hs}</div></div>')
        t0, out = e["t"], e["t"] + d - 0.18
        if kind == "slam":
            tweens.append(f'tl.fromTo("#b{i}-in",{{opacity:0,scale:2.4,rotation:-6}},'
                          f'{{opacity:1,scale:1,rotation:0,duration:0.14,ease:"power4.out"}},{t0:.3f});')
        elif kind == "clean":
            tweens.append(f'tl.fromTo("#b{i}-in",{{opacity:0,y:{int(30 * scale)}}},'
                          f'{{opacity:1,y:0,duration:0.18,ease:"power3.out"}},{t0:.3f});')
        else:
            tweens.append(f'tl.fromTo("#b{i}-in",{{opacity:0,scale:1.08,filter:"blur(10px)"}},'
                          f'{{opacity:1,scale:1,filter:"blur(0px)",duration:0.3,ease:"power2.out"}},{t0:.3f});')
        tweens.append(f'tl.fromTo("#b{i}-in",{{opacity:1}},{{opacity:0,duration:0.16,ease:"power1.in"}},{out:.3f});')
    title_html = ""
    if title:
        title_html = (f'<div id="title" class="clip" data-start="0" data-duration="{min(TITLE_LEN, dur):.3f}" '
                      f'data-track-index="2"><div class="title-in" id="title-in">{html.escape(title)}</div></div>')
        tweens.append('tl.fromTo("#title-in",{opacity:0,letterSpacing:"0.6em"},'
                      '{opacity:1,letterSpacing:"0.12em",duration:0.6,ease:"power3.out"},0.1);')
        tweens.append(f'tl.fromTo("#title-in",{{opacity:1}},{{opacity:0,duration:0.3}},{min(TITLE_LEN, dur) - 0.35:.3f});')
    badge_top = 0.64 if vertical else 0.7
    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body {{ margin: 0; background: transparent; }}
  #root {{ position: relative; width: {w}px; height: {h}px; overflow: hidden; background: transparent;
          font-family: "{font}", "Archivo Black", sans-serif; }}
  .badge {{ position: absolute; left: 0; right: 0; top: {badge_top * 100:.1f}%; text-align: center; }}
  .inner {{ display: inline-flex; flex-direction: column; align-items: center; gap: {int(6 * scale)}px; }}
  .big {{ font-size: {int(150 * scale)}px; line-height: 0.9; color: {text}; letter-spacing: 0.02em;
          text-shadow: 0 0 {int(28 * scale)}px {accent}, 0 {int(6 * scale)}px 0 {accent}; font-weight: 900; }}
  .hs {{ font-size: {int(34 * scale)}px; color: #111; background: {accent}; padding: {int(6 * scale)}px {int(16 * scale)}px;
         letter-spacing: 0.18em; font-weight: 900; }}
  #title {{ position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; }}
  .title-in {{ font-size: {int(110 * scale)}px; color: {text}; text-transform: uppercase; font-weight: 900;
               text-shadow: 0 0 {int(30 * scale)}px {accent}; text-align: center; padding: 0 5%; }}
</style>
</head>
<body>
<script src="assets/gsap.min.js"></script>
<div id="root" data-composition-id="main" data-start="0" data-duration="{dur:.3f}" data-width="{w}" data-height="{h}"
     data-fps="{timeline.fps}" data-layout-allow-overlap>
{chr(10).join(items)}
{title_html}
</div>
<script>
  const tl = gsap.timeline({{ paused: true }});
  {chr(10).join("  " + t for t in tweens)}
  window.__timelines["main"] = tl;
</script>
</body>
</html>
"""


def render_hyperframes(timeline: Timeline, style: dict, title: str, work_dir: Path, draft: bool,
                       log=None) -> Path:
    cli, node = tools.hyperframes_cli(), tools.node()
    if not cli or not node:
        raise tools.ToolError("HyperFrames is not installed")
    doc = composition_html(timeline, style, title)
    key = hashlib.sha1((doc + str(draft)).encode()).hexdigest()[:16]
    project = work_dir / f"overlay_{key}"
    out = work_dir / f"overlay_{key}.mov"
    if out.is_file() and out.stat().st_size > 0:
        return out
    project.mkdir(parents=True, exist_ok=True)
    (project / "index.html").write_text(doc, encoding="utf-8")
    # GSAP ships inside the pinned CLI package; copying it keeps rendering fully offline.
    vendored = sorted(cli.parent.parent.glob("dist/vendor/npm/gsap@*/dist/gsap.min.js"))
    if not vendored:
        raise tools.ToolError("GSAP not found in the HyperFrames package")
    (project / "assets").mkdir(exist_ok=True)
    shutil.copyfile(vendored[-1], project / "assets" / "gsap.min.js")
    env = dict(os.environ)
    env["HYPERFRAMES_FFMPEG_PATH"] = tools.ffmpeg()
    env["HYPERFRAMES_FFPROBE_PATH"] = tools.ffprobe()
    # Verified opt-outs in the pinned CLI: no telemetry, no update check, no auto-installs.
    env["HYPERFRAMES_NO_TELEMETRY"] = "1"
    env["DO_NOT_TRACK"] = "1"
    env["HYPERFRAMES_NO_UPDATE_CHECK"] = "1"
    env["HYPERFRAMES_NO_AUTO_INSTALL"] = "1"
    env["HYPERFRAMES_NO_OPTIONAL_INSTALL"] = "1"
    cmd = [node, str(cli), "render", str(project), "--format", "mov", "--fps", str(timeline.fps),
           "--quality", "draft" if draft else "standard", "--output", str(out), "--quiet"]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, cwd=str(project), creationflags=tools.CREATE_NO_WINDOW, timeout=1800)
    if log:
        log("\n".join((proc.stdout + proc.stderr).strip().splitlines()[-8:]))
    if proc.returncode != 0 or not out.is_file():
        raise tools.ToolError(f"HyperFrames render failed: {(proc.stderr or proc.stdout)[-500:]}")
    return out


# ----------------------------------------------------------------------------- FFmpeg fallback

def _esc_path(p: str) -> str:
    return p.replace("\\", "/").replace(":", "\\:")


def drawtext_filters(timeline: Timeline, style: dict, title: str, font_file: str) -> list[str]:
    """Same events as the HyperFrames overlay, drawn by FFmpeg (needs an explicit font on Windows)."""
    if not font_file or not Path(font_file).is_file():
        return []
    scale = min(timeline.width, timeline.height) / 1080
    accent = style.get("accent", "#ff3b3b").lstrip("#")
    font = _esc_path(font_file)
    y = 0.64 if timeline.height > timeline.width else 0.7
    out = []
    for e in overlay_events(timeline, style):
        t0, t1 = e["t"], e["t"] + _fit(e, timeline.duration)
        alpha = f"if(lt(t,{t0 + 0.1:.3f}),(t-{t0:.3f})/0.1,if(gt(t,{t1 - 0.15:.3f}),({t1:.3f}-t)/0.15,1))"
        if e["label"]:
            out.append(f"drawtext=fontfile='{font}':text='{e['label']}':fontsize={int(140 * scale)}:fontcolor=white:"
                       f"borderw={max(int(6 * scale), 2)}:bordercolor=0x{accent}:x=(w-text_w)/2:y=h*{y}:"
                       f"alpha='{alpha}':enable='between(t,{t0:.3f},{t1:.3f})'")
        if e["headshot"]:
            out.append(f"drawtext=fontfile='{font}':text='HEADSHOT':fontsize={int(34 * scale)}:fontcolor=black:"
                       f"box=1:boxcolor=0x{accent}:boxborderw={int(8 * scale)}:x=(w-text_w)/2:"
                       f"y=h*{y}+{int(150 * scale)}:alpha='{alpha}':enable='between(t,{t0:.3f},{t1:.3f})'")
    if title:
        safe = re.sub(r"[^\w \-!?.]", "", title)[:40]
        out.append(f"drawtext=fontfile='{font}':text='{safe}':fontsize={int(100 * scale)}:fontcolor=white:"
                   f"borderw={int(4 * scale)}:bordercolor=0x{accent}:x=(w-text_w)/2:y=(h-text_h)/2:"
                   f"enable='between(t,0.1,{TITLE_LEN:.2f})'")
    return out
