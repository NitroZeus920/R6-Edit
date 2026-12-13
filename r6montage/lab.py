"""Effect Lab: tune effects on one kill, preview them with the real renderer, save custom presets.

Everything here goes through the same code as a final montage (timeline.solve_pieces for the shot
layout, fx.processor for planning and rendering), so a preview looks exactly like the export.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import subprocess
import threading
import time
import traceback
import uuid
from dataclasses import asdict
from pathlib import Path

from . import config, media, render, selection, tools
from .config import cache_dir, deep_merge, load_preset
from .fx import curves, processor, timing
from .timeline import Segment, _src_to_out, solve_pieces

PREVIEW_SIZE = {"preview": (1280, 720), "final": (1920, 1080)}
MOTION_LIGHT = ["speed_ramp", "motion_blur", "zoom", "shake", "rotation", "flash", "bloom", "chromatic", "freeze",
                "beat_pulse"]

# ----------------------------------------------------------------------------- controls (drives the UI)


def _r(path, label, lo, hi, step, hint=""):
    return {"kind": "range", "path": path, "label": label, "min": lo, "max": hi, "step": step, "hint": hint}


def _s(path, label, options, hint=""):
    return {"kind": "select", "path": path, "label": label, "options": options, "hint": hint}


def _c(path, label, hint=""):
    return {"kind": "check", "path": path, "label": label, "hint": hint}


ATTACK_EASES = ["cubic_out", "quad_out", "expo_out", "back_out", "sine", "linear"]
RELEASES = ["exp", "expo_out", "cubic_out", "quad_out", "sine", "cubic", "quint", "linear"]


def _activation(fx: str, streak: bool = True) -> list[dict]:
    out = [_r(["effects", fx, "min_intensity"], "Only on kills stronger than", 0, 1.4, 0.05,
              "0 = every kill. Kill strength grows with the streak, headshots, music energy and drops."),
           _r(["effects", fx, "intensity_scaling"], "Scale with kill strength", 0, 1, 0.05,
              "0 = same size on every kill, 1 = bigger on stronger kills")]
    if streak:
        out.append(_r(["effects", fx, "min_streak"], "Minimum streak", 1, 5, 1))
        out.append(_c(["effects", fx, "anchor_only"], "Only on the shot's main kill"))
    return out


CONTROLS = [
    {"id": "speed_ramp", "label": "Speed ramp", "toggle": ["effects", "speed_ramp", "enabled"],
     "about": "Speeds up into the kill, slows down on it, and eases back. The kill always lands on its frame.",
     "params": [
         _r(["speed", "ramp_up_speed"], "Speed-up", 1.0, 2.5, 0.05),
         _r(["speed", "ramp_up_s"], "Speed-up length (s)", 0, 1.0, 0.05),
         _r(["speed", "slow_speed"], "Slow-motion speed", 0.2, 1.0, 0.05),
         _r(["speed", "slow_pre_s"], "Slow-mo before the kill (s of footage)", 0, 1.0, 0.05),
         _r(["speed", "slow_post_s"], "Slow-mo after the kill (s of footage)", 0, 1.5, 0.05),
         _r(["speed", "post_speed"], "Speed afterwards", 0.5, 2.0, 0.05),
         _r(["speed", "decel_s"], "Slowing down takes (s)", 0.05, 0.5, 0.01),
         _s(["speed", "decel_ease"], "Slowing-down curve", sorted(curves.SYMMETRIC)),
         _r(["speed", "accel_s"], "Speeding up takes (s)", 0.05, 0.5, 0.01),
         _s(["speed", "accel_ease"], "Speeding-up curve", sorted(curves.SYMMETRIC)),
         _s(["speed", "slowmo_mode"], "Slow-motion frames", ["flow", "nearest", "blend"],
            "flow = sharp in-between pictures along the measured motion, nearest = real frames only, "
            "blend = soft two-frame mix (ghosting)"),
     ]},
    {"id": "motion_blur", "label": "Motion blur", "toggle": ["effects", "motion_blur", "enabled"],
     "about": "Virtual camera shutter: blurs fast motion and camera moves; the HUD stays sharp.",
     "params": [
         _r(["effects", "motion_blur", "shutter_deg"], "Shutter angle (°)", 45, 360, 15, "180 = natural, 360 = heavy"),
         _r(["effects", "motion_blur", "max_samples"], "Quality (samples)", 2, 16, 1),
         _s(["effects", "motion_blur", "mode"], "Method", ["flow", "frames"],
            "flow = smear along measured motion, frames = average real frames"),
     ]},
    {"id": "zoom", "label": "Zoom punch", "toggle": ["effects", "zoom", "enabled"],
     "about": "A quick push-in on the kill that settles back.",
     "params": [
         _r(["effects", "zoom", "amount"], "Amount", 0, 0.3, 0.005),
         _r(["effects", "zoom", "attack_s"], "Attack (s)", 0.02, 0.5, 0.01),
         _r(["effects", "zoom", "release_s"], "Release (s)", 0.1, 2.0, 0.05),
         _s(["effects", "zoom", "attack_ease"], "Attack easing", ATTACK_EASES),
         _s(["effects", "zoom", "release"], "Release curve", RELEASES + ["spring"], "spring = swings past once and settles"),
         _r(["effects", "zoom", "spring_hz"], "Spring frequency (Hz)", 1, 6, 0.1),
         _r(["effects", "zoom", "overshoot"], "Spring overshoot", 0, 0.5, 0.01),
         _c(["effects", "zoom", "peak_on_impact"], "Reach the peak exactly on the kill frame"),
         *_activation("zoom"),
     ]},
    {"id": "shake", "label": "Impact shake", "toggle": ["effects", "shake", "enabled"],
     "about": "A kick on the hit, then a smooth decaying wobble (never faster than the footage can show).",
     "params": [
         _r(["effects", "shake", "amplitude_px"], "Wobble size (px at 1080p)", 0, 40, 1),
         _r(["effects", "shake", "kick_px"], "Kick size (px)", 0, 30, 1),
         _r(["effects", "shake", "kick_release_s"], "Kick release (s)", 0.05, 0.6, 0.01),
         _r(["effects", "shake", "kick_rebound"], "Kick rebound", 0, 0.6, 0.05, "how far it swings back the other way"),
         _s(["effects", "shake", "direction"], "Kick direction", ["auto", "vertical", "horizontal", "diagonal"]),
         _r(["effects", "shake", "freq_hz"], "Wobble frequency (Hz)", 1, 7.5, 0.1),
         _r(["effects", "shake", "duration_s"], "Duration (s)", 0.1, 1.5, 0.05),
         _r(["effects", "shake", "rotation_deg"], "Rotational wobble (°)", 0, 2, 0.05),
         _r(["effects", "shake", "attack_s"], "Attack (s)", 0.02, 0.4, 0.01, "never shorter than 3 frames"),
         _s(["effects", "shake", "attack_ease"], "Attack easing", ATTACK_EASES),
         _s(["effects", "shake", "decay"], "Decay curve", RELEASES),
         *_activation("shake"),
     ]},
    {"id": "rotation", "label": "Camera roll", "toggle": ["effects", "rotation", "enabled"],
     "about": "A small tilt on big kills, alternating direction.",
     "params": [
         _r(["effects", "rotation", "degrees"], "Angle (°)", 0, 6, 0.1),
         _r(["effects", "rotation", "attack_s"], "Attack (s)", 0.02, 0.5, 0.01),
         _r(["effects", "rotation", "release_s"], "Release (s)", 0.1, 2.0, 0.05),
         _s(["effects", "rotation", "attack_ease"], "Attack easing", ATTACK_EASES),
         _s(["effects", "rotation", "release"], "Release curve", RELEASES + ["spring"]),
         *_activation("rotation"),
     ]},
    {"id": "flash", "label": "Exposure flash", "toggle": ["effects", "flash", "enabled"],
     "about": "Brightens the frame like a camera exposure; blacks stay black.",
     "params": [
         _r(["effects", "flash", "stops"], "Strength (stops)", 0, 3, 0.05),
         _r(["effects", "flash", "attack_s"], "Attack (s)", 0.0, 0.2, 0.005),
         _r(["effects", "flash", "release_s"], "Release (s)", 0.05, 1.0, 0.01),
         _s(["effects", "flash", "attack_ease"], "Attack easing", ATTACK_EASES),
         _s(["effects", "flash", "release"], "Release curve", RELEASES),
         _c(["effects", "flash", "peak_on_impact"], "Brightest exactly on the kill frame"),
         *_activation("flash"),
     ]},
    {"id": "bloom", "label": "Highlight bloom", "toggle": ["effects", "bloom", "enabled"],
     "about": "Bright areas glow briefly after the hit.",
     "params": [
         _r(["effects", "bloom", "strength"], "Strength", 0, 1.5, 0.05),
         _r(["effects", "bloom", "attack_s"], "Attack (s)", 0.02, 0.4, 0.01),
         _r(["effects", "bloom", "release_s"], "Release (s)", 0.05, 1.5, 0.05),
         _s(["effects", "bloom", "attack_ease"], "Attack easing", ATTACK_EASES),
         _s(["effects", "bloom", "release"], "Release curve", RELEASES),
         *_activation("bloom"),
     ]},
    {"id": "chromatic", "label": "Colour split", "toggle": ["effects", "chromatic", "enabled"],
     "about": "Chromatic aberration: red/blue edges split outwards on the hit.",
     "params": [
         _r(["effects", "chromatic", "amount_px"], "Amount (px at the edge)", 0, 20, 0.5),
         _r(["effects", "chromatic", "attack_s"], "Attack (s)", 0.02, 0.4, 0.01),
         _r(["effects", "chromatic", "release_s"], "Release (s)", 0.05, 1.0, 0.01),
         _s(["effects", "chromatic", "attack_ease"], "Attack easing", ATTACK_EASES),
         _s(["effects", "chromatic", "release"], "Release curve", RELEASES),
         *_activation("chromatic"),
     ]},
    {"id": "freeze", "label": "Freeze frame", "toggle": ["effects", "freeze", "enabled"],
     "about": "Holds the kill frame with a slow push-in and desaturation (multikills only).",
     "params": [
         _r(["effects", "freeze", "duration_s"], "Hold (s)", 0.1, 1.0, 0.05),
         _c(["effects", "freeze", "sync_to_beat"], "End the hold on the beat grid (sixteenths of the song)"),
         _r(["effects", "freeze", "min_streak"], "Minimum streak", 1, 5, 1),
         _r(["effects", "freeze", "push_zoom"], "Push-in", 0, 0.1, 0.005),
         _r(["effects", "freeze", "desaturate"], "Desaturation", 0, 1, 0.05),
         _r(["effects", "freeze", "flash_stops"], "Flash (stops)", 0, 2, 0.05),
     ]},
    {"id": "beat_pulse", "label": "Beat pulse", "toggle": ["effects", "beat_pulse", "enabled"],
     "about": "A tiny zoom pulse on loud beats of the song.",
     "params": [
         _r(["effects", "beat_pulse", "amount"], "Amount", 0, 0.06, 0.002),
         _r(["effects", "beat_pulse", "min_energy"], "Only on beats louder than", 0, 1, 0.05),
         _r(["effects", "beat_pulse", "min_gap_s"], "At most one pulse every (s)", 0, 3, 0.1),
         _r(["effects", "beat_pulse", "attack_s"], "Attack (s)", 0.02, 0.3, 0.01),
         _r(["effects", "beat_pulse", "release_s"], "Release (s)", 0.05, 0.6, 0.01),
         _s(["effects", "beat_pulse", "attack_ease"], "Attack easing", ATTACK_EASES),
         _s(["effects", "beat_pulse", "release"], "Release curve", RELEASES),
     ]},
    {"id": "timing", "label": "Shared impact timing", "toggle": None,
     "about": "Moves or stretches every impact effect together, so they stay one coordinated hit.",
     "params": [
         _r(["effects", "timing", "offset_s"], "Shift after the kill (s)", -0.1, 0.2, 0.005),
         _r(["effects", "timing", "attack_scale"], "Attack length ×", 0.5, 2.0, 0.05),
         _r(["effects", "timing", "release_scale"], "Release length ×", 0.5, 2.0, 0.05),
     ]},
    {"id": "director", "label": "Director", "toggle": None,
     "about": "How strongly each kill is rated, which decides which effects fire and how big they are.",
     "params": [
         _r(["effects", "director", "intensity"], "Overall intensity", 0.2, 1.6, 0.05),
         _r(["effects", "director", "energy_weight"], "Music energy influence", 0, 1, 0.05),
         _r(["effects", "director", "headshot_bonus"], "Headshot bonus", 0, 0.4, 0.01),
         _r(["effects", "director", "drop_bonus"], "Drop bonus", 0, 0.6, 0.01),
         _r(["effects", "director", "non_anchor_scale"], "Earlier kills in a shot (scale)", 0, 1, 0.05),
         _r(["effects", "director", "cooldown_s"], "Cooldown between kills (s)", 0, 1.5, 0.05),
     ]},
]


def _q(fx, label, series, strength, duration=None, curve=None, options=RELEASES, full=None):
    """One effect in the quick editor: what the intensity (%), duration (ms) and curve boxes change.
    strength: [path, value at 0 %, value at 100 %]; more than one path keeps their proportions."""
    return {"id": fx, "label": label, "series": series, "toggle": ["effects", fx, "enabled"], "strength": strength,
            "duration": duration, "curve": curve, "options": options, "full": full}


def _e(fx, key, hi, lo=0):
    return [["effects", fx, key], lo, hi]


QUICK = [
    _q("shake", "Screen shake", "shake", [_e("shake", "amplitude_px", 40), _e("shake", "kick_px", 30)],
       {"paths": [["effects", "shake", "duration_s"]], "min": 100, "max": 1500}, [["effects", "shake", "decay"]],
       full=40),
    _q("zoom", "Zoom punch", "zoom", [_e("zoom", "amount", 0.3)],
       {"paths": [["effects", "zoom", "release_s"]], "min": 100, "max": 2000}, [["effects", "zoom", "release"]],
       RELEASES + ["spring"], full=0.3),
    _q("flash", "Exposure flash", "exposure", [_e("flash", "stops", 3)],
       {"paths": [["effects", "flash", "release_s"]], "min": 50, "max": 1000}, [["effects", "flash", "release"]],
       full=3),
    _q("rotation", "Camera roll", "rotation", [_e("rotation", "degrees", 6)],
       {"paths": [["effects", "rotation", "release_s"]], "min": 100, "max": 2000},
       [["effects", "rotation", "release"]], RELEASES + ["spring"], full=6),
    _q("bloom", "Highlight bloom", "bloom", [_e("bloom", "strength", 1.5)],
       {"paths": [["effects", "bloom", "release_s"]], "min": 50, "max": 1500}, [["effects", "bloom", "release"]],
       full=1.5),
    _q("chromatic", "Colour split", "chroma", [_e("chromatic", "amount_px", 20)],
       {"paths": [["effects", "chromatic", "release_s"]], "min": 50, "max": 1000},
       [["effects", "chromatic", "release"]], full=20),
    _q("speed_ramp", "Speed ramp (slow motion)", "slow", [[["speed", "slow_speed"], 1.0, 0.2]],
       {"paths": [["speed", "decel_s"], ["speed", "accel_s"]], "min": 50, "max": 500},
       [["speed", "decel_ease"], ["speed", "accel_ease"]], sorted(curves.SYMMETRIC), full=0.8),
    _q("freeze", "Freeze frame", "desat", [_e("freeze", "desaturate", 1)],
       {"paths": [["effects", "freeze", "duration_s"]], "min": 100, "max": 1000}, full=1),
    _q("beat_pulse", "Beat pulse", "zoom", [_e("beat_pulse", "amount", 0.06)],
       {"paths": [["effects", "beat_pulse", "release_s"]], "min": 50, "max": 600},
       [["effects", "beat_pulse", "release"]], full=0.06),
    _q("motion_blur", "Motion blur", None, [_e("motion_blur", "shutter_deg", 360)]),
]


def schema() -> dict:
    return {"controls": CONTROLS, "quick": QUICK}


# ----------------------------------------------------------------------------- shots

def list_shots(kills: list, preset: dict) -> list[dict]:
    """Every shot (single kill or multikill cluster) the Lab can preview, best first."""
    shots = selection.build_shots(kills, preset["selection"]["cluster_gap_s"])
    out = []
    for s in shots:
        d = s.describe()
        d["approximate"] = any(k.source_for(s.clip_id).approximate for k in s.kills if k.source_for(s.clip_id))
        out.append({k: d[k] for k in ("shot_id", "streak", "headshots", "operator", "map", "date", "kill_times",
                                       "kills_meta", "clip_duration", "approximate")})
    out.sort(key=lambda d: d["date"] or "", reverse=True)     # newest first ...
    out.sort(key=lambda d: -d["streak"])                     # ... within each streak size
    return out


def find_shot(kills: list, preset: dict, shot_id: str, kill_index: int | None = None):
    for s in selection.build_shots(kills, preset["selection"]["cluster_gap_s"]):
        if s.shot_id == shot_id:
            if kill_index is not None and 0 <= kill_index < len(s.kills) - 1:
                # Preview an earlier kill of the cluster as the shot's main kill.
                s = selection.Shot(shot_id=f"{s.shot_id}@{kill_index}", kills=s.kills[:kill_index + 1],
                                   clip_id=s.clip_id, video_path=s.video_path,
                                   kill_times=s.kill_times[:kill_index + 1], clip_duration=s.clip_duration,
                                   play_id=s.play_id)
            return s
    raise KeyError(f"Shot '{shot_id}' not found (re-sync Medal?)")


# ----------------------------------------------------------------------------- presets

def effective_preset(base_id: str, overrides: dict | None) -> dict:
    p = load_preset(base_id)
    if p.get("engine") != "v2":
        raise ValueError(f"'{p['name']}' uses the old effects engine; the Effect Lab works with V2 presets only.")
    o = overrides or {}
    p["speed"] = deep_merge(p["speed"], o.get("speed") or {})
    p["effects"] = deep_merge(p["effects"], o.get("effects") or {})
    return p


def before_preset(preset: dict) -> dict:
    """The comparison 'before': same framing and grade, every motion/light effect off."""
    p = copy.deepcopy(preset)
    for k in MOTION_LIGHT:
        p["effects"].setdefault(k, {})["enabled"] = False
    p["speed"]["enabled"] = False
    return p


def speed_cfg(preset: dict, streak: int, bpm: float | None = None) -> dict:
    """Same rules as the montage timeline (timeline._Layout.speed_cfg)."""
    s, fx = preset["speed"], preset["effects"]
    enabled = s.get("enabled", True) and fx["speed_ramp"].get("enabled", True)
    f = timing.freeze_hold(fx["freeze"], streak, bpm)
    if not enabled:
        return {"pre": 1.0, "ru": 1.0, "R": 0.0, "ss": 1.0, "sp": 0.0, "so": 0.0, "post": 1.0, "f": f}
    return {"pre": s["pre_speed"], "ru": s["ramp_up_speed"], "R": s["ramp_up_s"], "ss": s["slow_speed"],
            "sp": s["slow_pre_s"], "so": s["slow_post_s"], "post": s["post_speed"], "f": f}


def layout(shot, preset: dict, fps: int, bpm: float | None = None) -> tuple[int, int]:
    """(impact frame, total frames) for the shot with this preset's pacing (as in the timeline)."""
    pc = preset["pacing"]
    cfg = speed_cfg(preset, shot.streak, bpm)
    a, first = shot.anchor_time, shot.kill_times[0]
    src_pre = (a - first) + pc["context_pre_s"]
    normal_pre = max(src_pre - cfg["sp"] - cfg["R"] * cfg["ru"], 0)
    out_pre = normal_pre / cfg["pre"] + cfg["R"] + cfg["sp"] / cfg["ss"]
    out_post = cfg["so"] / cfg["ss"] + cfg["f"] + max(pc["context_post_s"] - cfg["so"], 0) / cfg["post"]
    out_pre = max(out_pre, cfg["sp"] / cfg["ss"] + cfg["R"] + 0.15)
    out_post = max(out_post, cfg["so"] / cfg["ss"] + cfg["f"] + 0.2)
    imp = max(int(round(out_pre * fps)), 2)
    return imp, imp + max(int(round(out_post * fps)), 2)


def build_segment(shot, preset: dict, *, fps: int, energy: float = 0.8, drop: bool = False,
                  frames: tuple[int, int] | None = None, bpm: float | None = None) -> Segment:
    imp, total = frames or layout(shot, preset, fps, bpm)
    cfg = speed_cfg(preset, shot.streak, bpm)
    seg = Segment(index=0, shot=shot.describe(), video_path=shot.video_path, clip_duration=shot.clip_duration,
                  cut_in=0, cut_out=total, impact_frame=imp)
    seg.pieces = solve_pieces(shot.anchor_time, shot.clip_duration, imp / fps, (total - imp) / fps, cfg)
    meta = seg.shot.get("kills_meta", [])
    for j, kt in enumerate(shot.kill_times):
        anchor = j == len(shot.kill_times) - 1
        t = imp / fps if anchor else _src_to_out(seg.pieces, kt)
        if t is None:
            continue
        m = meta[j] if j < len(meta) else {}
        seg.events.append({"t": round(t, 4), "anchor": anchor, "streak": m.get("streak", 1),
                           "headshot": m.get("headshot", False), "energy": float(energy),
                           "drop": bool(drop and anchor)})
    return seg


def beat_grid(seg: Segment, fps: int, bpm: float | None, energy: float) -> tuple[list[float], list[float]]:
    """A synthetic beat grid through the impact, so beat pulses can be previewed without a song."""
    if not bpm or bpm <= 0:
        return [], []
    step, t_imp, dur = 60.0 / bpm, seg.impact_frame / fps, seg.frames / fps
    beats = [t_imp + k * step for k in range(-int(t_imp / step) - 1, int((dur - t_imp) / step) + 2)]
    beats = [round(b, 4) for b in beats if 0 <= b <= dur]
    return beats, [float(energy)] * len(beats)


# ----------------------------------------------------------------------------- planning / curves

def _spec(req: dict) -> dict:
    """Normalised request: what fully determines a preview."""
    return {"shot_id": str(req["shot_id"]), "kill_index": req.get("kill_index"),
            "base": str(req.get("base") or "aggressive_velocity"), "overrides": req.get("overrides") or {},
            "energy": float(req.get("energy", 0.8)), "drop": bool(req.get("drop", False)),
            "bpm": float(req.get("bpm") or 0), "fps": int(req.get("fps", 30)),
            "quality": "final" if req.get("quality") == "final" else "preview",
            "game_audio": bool(req.get("game_audio", True))}


def plan(kills: list, req: dict, *, before: bool = False) -> dict:
    spec = _spec(req)
    preset = effective_preset(spec["base"], spec["overrides"])
    shot = find_shot(kills, preset, spec["shot_id"], spec["kill_index"])
    fps = spec["fps"]
    frames = layout(shot, preset, fps, spec["bpm"])          # the "before" keeps the same window and impact frame
    if before:
        preset = before_preset(preset)
    seg = build_segment(shot, preset, fps=fps, energy=spec["energy"], drop=spec["drop"], frames=frames,
                        bpm=spec["bpm"])
    probe = media.probe_clip(seg.video_path)
    beats, energies = beat_grid(seg, fps, spec["bpm"], spec["energy"])
    sp = processor.plan_segment(seg, preset["effects"], preset["speed"], fps=fps, src_w=probe["width"],
                                src_h=probe["height"], src_fps=probe.get("fps") or 30.0, beats=beats,
                                beat_energy=energies)
    return {"spec": spec, "preset": preset, "shot": shot, "seg": seg, "probe": probe, "plan": sp}


def curves_payload(kills: list, req: dict) -> dict:
    p = plan(kills, req)
    seg, shot = p["seg"], p["shot"]
    return {"curves": p["plan"].curves(), "fine": p["plan"].curves(4), "fps": p["spec"]["fps"], "frames": seg.frames,
            "impact_frame": seg.impact_frame, "events": seg.events,
            "shot": {"operator": shot.operator, "map": shot.map, "streak": shot.streak,
                     "kill_times": shot.kill_times},
            "pieces": [{"kind": pc.kind, "out_start": round(pc.out_start, 4), "out_end": round(pc.out_end, 4),
                        "src_start": round(pc.src_start, 4), "src_end": round(pc.src_end, 4)} for pc in seg.pieces]}


# ----------------------------------------------------------------------------- rendering

def _key(spec: dict, preset: dict, seg: Segment, audio_inputs: list, encoder: str, before: bool) -> str:
    """Everything that changes the pixels or the sound: spec, the full resolved preset (minus its
    name), the exact shot layout, the source file's identity, audio routing and the encoder."""
    src = Path(seg.video_path)
    st = src.stat() if src.is_file() else None
    blob = json.dumps({"spec": spec, "preset": {k: v for k, v in preset.items() if k not in ("name", "description")},
                       "seg": asdict(seg), "src": [str(src), st.st_size if st else 0, st.st_mtime_ns if st else 0],
                       "audio": audio_inputs, "encoder": encoder, "before": before,
                       "v": render.PIPELINE_VERSION}, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def render_preview(kills: list, req: dict, settings: dict, *, before: bool = False, cancel=None,
                   on_frame=None) -> Path:
    """Render one shot with the real engine into cache/lab/previews (cached by spec)."""
    p = plan(kills, req, before=before)
    spec, preset, seg, probe, sp = p["spec"], p["preset"], p["seg"], p["probe"], p["plan"]
    out_dir = cache_dir(settings, "lab", "previews")
    opts = render.RenderOptions(music_path="", audio={"game": spec["game_audio"], "mic": False, "discord": False})
    audio_inputs = render._audio_inputs(probe, opts, preset["audio"])
    encoder = tools.pick_encoder(settings.get("encoder", "auto"))
    out = out_dir / f"{'before' if before else 'after'}_{_key(spec, preset, seg, audio_inputs, encoder, before)}.mp4"
    if out.is_file():
        render.touch(out)
        return out
    w, h = PREVIEW_SIZE[spec["quality"]]
    tmp_v, tmp_a = out_dir / (out.stem + ".v.mp4"), out_dir / (out.stem + ".wav")
    try:
        processor.render_segment(seg, sp, preset=preset, src_w=probe["width"], src_h=probe["height"], out_w=w,
                                 out_h=h, vertical_mode="crop", encoder=encoder,
                                 quality="intermediate" if spec["quality"] == "final" else "preview",
                                 audio_inputs=audio_inputs, video_out=tmp_v, audio_out=tmp_a, work=out_dir,
                                 cancel=cancel, on_frame=on_frame)
        part = out.with_suffix(".partial.mp4")
        cmd = [tools.ffmpeg(), "-hide_banner", "-y", "-v", "error", "-i", str(tmp_v), "-i", str(tmp_a),
               "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
               "-movflags", "+faststart", str(part)]
        proc = subprocess.run(cmd, capture_output=True, creationflags=tools.CREATE_NO_WINDOW)
        if proc.returncode != 0:
            raise tools.ToolError(proc.stderr.decode(errors="replace")[-400:])
        part.replace(out)
    finally:
        for f in (tmp_v, tmp_a, out_dir / (tmp_v.stem + ".v2.txt")):
            f.unlink(missing_ok=True)
    try:
        render.prune_cache(settings)
    except OSError:
        pass
    return out


class LabJobs:
    """Background preview renders (one at a time), with progress and cancel."""

    def __init__(self):
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()

    def start(self, kills: list, req: dict, settings: dict) -> str:
        job_id = uuid.uuid4().hex[:10]
        job = {"status": "queued", "percent": 0.0, "message": "Queued", "error": None, "result": None,
               "cancel": threading.Event()}
        self.jobs[job_id] = job
        threading.Thread(target=self._run, args=(job, kills, req, settings), daemon=True).start()
        return job_id

    def _run(self, job: dict, kills: list, req: dict, settings: dict):
        with self.lock:
            if job["cancel"].is_set():
                job["status"] = "cancelled"
                return
            job["status"] = "running"
            t0 = time.time()
            try:
                parts = [False, True] if req.get("compare", True) else [False]
                result = {}
                for i, before in enumerate(parts):
                    label = "original" if before else "edited"

                    def on_frame(n, total, i=i, label=label):
                        job["percent"] = round(100 * (i + n / total) / len(parts), 1)
                        job["message"] = f"Rendering {label} ({n}/{total} frames)"

                    job["message"] = f"Rendering {label}"
                    path = render_preview(kills, req, settings, before=before, cancel=job["cancel"],
                                          on_frame=on_frame)
                    result["before" if before else "after"] = path.name
                job["percent"] = 100.0
                job["result"] = result | {"seconds": round(time.time() - t0, 1)}
                job["status"] = "done"
                job["message"] = "Ready"
            except InterruptedError:
                job["status"] = "cancelled"
                job["message"] = "Cancelled"
            except Exception as exc:  # shown in the Lab, never swallowed
                job["status"] = "error"
                job["error"] = str(exc)
                job["message"] = "Failed"
                traceback.print_exc()

    def status(self, job_id: str) -> dict | None:
        job = self.jobs.get(job_id)
        return None if job is None else {k: v for k, v in job.items() if k != "cancel"}

    def cancel(self, job_id: str):
        job = self.jobs.get(job_id)
        if job:
            job["cancel"].set()


# ----------------------------------------------------------------------------- saving presets

SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    slug = SLUG_RE.sub("_", (name or "").lower()).strip("_")[:40]
    if not slug:
        raise ValueError("Give the preset a name (letters or numbers).")
    return slug


def root_preset(preset_id: str) -> str:
    """The built-in preset a (possibly custom) preset ultimately extends."""
    seen, pid = set(), preset_id
    while pid.startswith("user_") and pid not in seen:
        seen.add(pid)
        pid = load_preset(pid).get("extends") or "aggressive_velocity"
    return pid


def save_preset(name: str, description: str, base: str, overrides: dict, *, overwrite: bool = False,
                preset_dir: Path | None = None) -> dict:
    """Save the Lab's current settings as presets/user_<slug>.json. Built-in presets are never touched."""
    preset_dir = preset_dir or config.PRESET_DIR
    pid = "user_" + slugify(name)
    file = (preset_dir / f"{pid}.json").resolve()
    if file.parent != preset_dir.resolve():
        raise ValueError("Invalid preset name.")
    if file.exists() and not overwrite:
        raise FileExistsError(f"A custom preset called '{name}' already exists.")
    root = root_preset(base)
    eff = effective_preset(base, overrides)
    data = {"name": name.strip()[:60] or pid, "description": (description or "").strip()[:240]
            or f"Custom preset based on {load_preset(root)['name']}, made in the Effect Lab.",
            "extends": root, "speed": eff["speed"], "effects": eff["effects"]}
    file.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return {"id": pid, "file": file.name}


def delete_preset(preset_id: str, preset_dir: Path | None = None) -> None:
    preset_dir = preset_dir or config.PRESET_DIR
    if not re.fullmatch(r"user_[a-z0-9_]{1,40}", preset_id or ""):
        raise ValueError("Only custom presets can be deleted.")
    (preset_dir / f"{preset_id}.json").unlink(missing_ok=True)
