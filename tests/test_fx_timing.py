"""Shared impact timing, coordinated light, motion-compensated slow motion and the quick editor."""

import copy
import json

import cv2
import numpy as np
import pytest

from r6montage import lab
from r6montage.config import ROOT, deep_merge, load_preset
from r6montage.fx import curves, director, processor, timemap, timing
from r6montage.timeline import solve_pieces

FPS = 30
BASE = json.loads((ROOT / "presets" / "_base.json").read_text(encoding="utf-8"))["effects"]
T = np.arange(90) / FPS
KILL = 30                                        # frame


def shot(over, seed=1234, events=None, freezes=None):
    fx = deep_merge(copy.deepcopy(BASE), over)
    events = events or [{"t": KILL / FPS, "streak": 5, "anchor": True, "energy": 0.9, "drop": True, "seed": seed}]
    return director.ShotDirector(events, fx, duration=3, fps=FPS, src_w=1920, src_h=1080, freezes=freezes)


ON = {"enabled": True, "min_intensity": 0}


# ----------------------------------------------------------------------------- shared timing

@pytest.mark.parametrize("name", ["zoom", "rotation", "flash", "bloom", "chromatic"])
def test_every_impact_effect_rises_around_the_kill_frame(name):
    env = timing.envelope(name, {**BASE[name]}, T, KILL / FPS, fps=FPS)
    assert env[:KILL - 2].max() == 0
    assert 0.25 < env[KILL] < 0.9 or name == "flash"         # half way up on the kill itself ...
    assert KILL <= int(np.argmax(env)) <= KILL + 2           # ... and at the top right after it
    on_peak = timing.envelope(name, {**BASE[name], "peak_on_impact": True}, T, KILL / FPS, fps=FPS)
    assert on_peak[KILL] == pytest.approx(1.0, abs=0.02) and int(np.argmax(on_peak)) == KILL


def test_shared_timing_moves_and_stretches_the_whole_impact():
    names = ["zoom", "rotation", "flash", "bloom", "chromatic"]
    fine = np.arange(0, 3, 0.001)
    for n in names:
        a = timing.envelope(n, BASE[n], fine, 1.0, fps=FPS)
        b = timing.envelope(n, BASE[n], fine, 1.0, fps=FPS, shared={"offset_s": 0.1})
        assert np.allclose(a[:-100], b[100:], atol=0.02)
        longer = timing.envelope(n, BASE[n], fine, 1.0, fps=FPS, shared={"release_scale": 2.0})
        assert longer.sum() > 1.5 * a.sum()


@pytest.mark.parametrize("curve", ["exp", "expo_out", "sine", "spring"])
def test_release_curves_settle(curve):
    env = timing.envelope("zoom", {**BASE["zoom"], "release": curve}, T, KILL / FPS, fps=FPS)
    assert abs(env[-1]) < 0.01 and np.abs(np.diff(env)).max() < 0.55


@pytest.mark.parametrize("overshoot", [0.05, 0.12, 0.3])
def test_spring_swings_past_by_exactly_the_requested_share(overshoot):
    t = np.linspace(0, 4, 8001)
    x = curves.spring_release(t, 0.5, 3.0, overshoot)
    assert np.all(x[t <= 0.5] == 1) and x.min() == pytest.approx(-overshoot, abs=0.003) and abs(x[-1]) < 1e-3


def test_zoom_punch_is_never_a_one_frame_jump():
    for pid in ("aggressive_velocity", "impact_phonk", "dark_phonk", "clean_velocity"):
        fx = load_preset(pid)["effects"]
        fx["zoom"]["attack_s"] = 0.0                         # even when asked for
        d = director.ShotDirector([{"t": 1.0, "streak": 5, "anchor": True, "energy": 1, "drop": True}], fx,
                                  duration=3, fps=FPS, src_w=1920, src_h=1080)
        z = d.raw_camera(T).zoom - 1
        assert np.abs(np.diff(z)).max() < 0.56 * z.max()


def test_shake_dies_away_instead_of_growing():
    ratios = []
    for seed in range(1000, 1400, 5):
        cam = shot({"shake": ON, "zoom": {"enabled": False}}, seed=seed).raw_camera(T)
        m = np.hypot(cam.tx, cam.ty)
        ratios.append(m[KILL + 5:].max() / m[KILL - 2:KILL + 5].max())
    assert max(ratios) < 1 and np.percentile(ratios, 95) < 0.8 and np.median(ratios) < 0.5


def test_shake_direction():
    cam = shot({"shake": {**ON, "amplitude_px": 0, "direction": "horizontal"}}).raw_camera(T)
    assert np.abs(cam.tx).max() > 3 and not np.any(cam.ty)


# ----------------------------------------------------------------------------- light

def test_simultaneous_flashes_do_not_add_up_and_glow_steps_back():
    over = {"flash": {**ON, "stops": 1.2}, "freeze": {"enabled": True, "flash_stops": 1.0}, "bloom": ON}
    alone = shot({"flash": {**ON, "stops": 1.2}}).light(T)["exposure"].max()
    both = shot(over, freezes=[(1.0, 1.3)]).light(T)
    assert both["exposure"].max() < 1.2 * alone
    no_flash = shot({"flash": {"enabled": False}, "bloom": ON}).light(T)["bloom"].max()
    assert both["bloom"].max() < 0.85 * no_flash


def test_exposure_never_clips_highlights():
    lut = processor._exposure_lut(2.0).astype(int)
    assert len(set(lut[200:256])) > 15 and lut[240] < 255 and lut[0] == 0
    assert np.array_equal(processor._exposure_lut(0.0), np.arange(256))


# ----------------------------------------------------------------------------- velocity

def test_slowing_down_and_speeding_up_are_shaped_separately():
    cfg = {"pre": 1.0, "ru": 1.0, "R": 0.0, "ss": 0.4, "sp": 0.4, "so": 0.4, "post": 1.0, "f": 0.0}
    pieces = solve_pieces(12.0, 30.0, 2.4, 2.0, cfg)

    def ramps(**kw):
        tm = timemap.build(pieces, fps=FPS, clip_duration=30, t_impact=2.4, s_impact=12.0, **kw)
        moving = np.abs(np.diff(tm.v)) / (tm.t[1] - tm.t[0]) > 0.3
        assert abs(float(tm.source_time(2.4)) - 12.0) < 1e-4
        return (moving & (tm.t[1:] < 2.4) & (tm.t[1:] > 1.0)).mean(), (moving & (tm.t[1:] > 2.4)).mean()
    d1, a1 = ramps(ease_s=0.1, accel_s=0.4)
    d2, a2 = ramps(ease_s=0.4, accel_s=0.1)
    assert d2 > d1 * 1.5 and a1 > a2 * 1.5


def test_older_presets_use_their_one_easing_for_both_directions():
    s = load_preset("dark_cinematic")["speed"]
    assert s["decel_s"] == s["accel_s"] == s["ease_s"] == 0.3


@pytest.mark.parametrize("bpm", [90, 128, 140, 174])
def test_freeze_ends_on_the_beat_grid(bpm):
    fz = {"enabled": True, "duration_s": 0.25, "min_streak": 3, "sync_to_beat": True}
    f = timing.freeze_hold(fz, 4, bpm)
    step = 60 / bpm / 4
    assert f > 0 and abs(f / step - round(f / step)) < 1e-9 and abs(f - 0.25) <= step / 2 + 1e-9
    assert timing.freeze_hold(fz, 2, bpm) == 0 and timing.freeze_hold({**fz, "sync_to_beat": False}, 4, bpm) == 0.25


# ----------------------------------------------------------------------------- slow motion

class Source:
    """A textured world sliding sideways behind a still, white HUD label."""

    def __init__(self, shift=24, n=8, cut=None):
        rng = np.random.default_rng(1)
        world = cv2.GaussianBlur(rng.integers(0, 200, (540, 1400, 3), dtype=np.uint8), (0, 0), 4)
        world = cv2.normalize(world, None, 10, 190, cv2.NORM_MINMAX)
        self.world, self.shift, self.cut = world, shift, cut
        self.frames = [self.at(i) for i in range(n)]

    def at(self, x):
        world = self.world[::-1, ::-1] if self.cut is not None and x >= self.cut else self.world
        f = world[:, int(round(x * self.shift)):][:, :960].copy()
        for k in range(4):
            cv2.putText(f, "4 VS 1", (330, 90 + 22 * k), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        return f

    def get(self, i):
        return self.frames[min(max(i, 0), len(self.frames) - 1)]


def slow(source, x, mode="flow", speed=0.3):
    r = processor.FrameRenderer.__new__(processor.FrameRenderer)
    r.cv2, r.w, r.h, r._pair_cache, r._still = cv2, 960, 540, None, {}
    r.p = type("P", (), {"s0": 0.0, "src_fps": 30.0, "slowmo_mode": mode})()
    return r.slow_frame(source, x / 30.0, speed)


def err(a, b):
    return np.abs(a.astype(int) - b.astype(int))


def test_slow_motion_shows_one_sharp_picture_and_a_still_hud():
    src = Source()
    truth = src.at(3.5)
    flow, blend = slow(src, 3.5), slow(src, 3.5, "blend")
    world, hud = np.s_[200:500, 60:860], np.s_[70:165, 330:420]
    assert err(flow[world], truth[world]).mean() < 0.3 * err(blend[world], truth[world]).mean()
    white = truth[hud].min(axis=2) > 250
    assert (flow[hud].min(axis=2)[white] > 235).mean() > 0.97


def test_slow_motion_falls_back_to_a_real_frame_at_a_scene_change():
    src = Source(cut=4)
    assert np.array_equal(slow(src, 3.4), src.get(3)) and np.array_equal(slow(src, 3.6), src.get(4))


def test_a_hold_is_always_a_real_frame():
    src = Source()
    assert np.array_equal(slow(src, 3.4, speed=0.0), src.get(3))
    assert np.array_equal(slow(src, 3.4, "blend", speed=0.0), src.get(3))


# ----------------------------------------------------------------------------- quick editor

def test_quick_editor_points_at_real_settings():
    base, cards = load_preset("aggressive_velocity"), {c["id"]: c for c in lab.schema()["controls"]}

    def get(path):
        v = base
        for k in path:
            v = v[k]
        return v
    plan_keys = {"shake", "zoom", "exposure", "rotation", "bloom", "chroma", "slow", "desat", None}
    for q in lab.schema()["quick"]:
        assert q["id"] in cards and q["series"] in plan_keys and isinstance(get(q["toggle"]), bool)
        for path, lo, hi in q["strength"]:
            assert isinstance(get(path), (int, float)) and lo != hi
        for path in (q["duration"] or {}).get("paths", []):
            assert isinstance(get(path), (int, float))
        for path in q["curve"] or []:
            assert get(path) in q["options"], (q["id"], path, get(path))


# ----------------------------------------------------------------------------- cuts between shots

@pytest.mark.parametrize("kind", ["zoom", "whip", "flash"])
def test_transitions_are_smooth_and_leave_the_shot_alone(kind):
    n, frames = 5, 90
    off = {k: {"enabled": False} for k in ("zoom", "shake", "flash", "freeze", "rotation", "bloom", "chromatic")}
    fx = deep_merge(copy.deepcopy(BASE), off)
    for side, at in (("in", n / 2 / FPS), ("out", (frames - n / 2) / FPS)):
        d = director.ShotDirector([], fx, duration=frames / FPS, fps=FPS, src_w=1920, src_h=1080,
                                  cuts=[(at, side, kind, n / FPS)])
        cam, light = d.camera(T), d.light(T)
        assert np.allclose(cam.zoom[30:60], 1) and not np.any(cam.tx[30:60]) and light["exposure"][35:60].max() < 0.02
        assert np.abs(np.diff(cam.zoom)).max() < 0.12 and np.abs(np.diff(cam.tx)).max() < 90
        assert np.all(cam.zoom >= d.required_zoom(cam) - 1e-9)                      # no borders
        assert light["exposure"].max() <= fx["transitions"]["flash_stops"] + 1e-6
        moved = {"zoom": cam.zoom - 1, "whip": np.abs(cam.tx), "flash": light["exposure"]}[kind]
        assert moved.max() > 0.05 and (np.argmax(moved) < 6 if side == "in" else np.argmax(moved) > 84)


def test_montage_never_uses_the_destructive_ffmpeg_transitions():
    from r6montage.timeline import XFADE_TYPES
    assert not {"fadewhite", "zoomin", "dissolve", "smoothleft"} & set(XFADE_TYPES.values())


@pytest.mark.parametrize("pid", ["aggressive_velocity", "cinematic", "clean_velocity", "dark_phonk", "impact_phonk"])
def test_no_second_hit_after_the_shake(pid):
    """In every stock preset the shake is strongest on the kill, not 150 ms later."""
    from r6montage.config import load_preset
    fx = load_preset(pid)["effects"]
    fx["shake"].update(enabled=True, min_intensity=0)
    t = np.arange(0, 3, 1 / 120)
    for k in range(40):
        hit = {"t": 1.0, "streak": 4, "anchor": True, "energy": 0.8, "seed": 1000 + k * 7919}
        cam = director.ShotDirector([hit], fx, duration=3, fps=FPS, src_w=1920, src_h=1080).raw_camera(t)
        size = np.hypot(cam.tx, cam.ty)
        assert size[t > 1.1].max() < size[(t > 0.95) & (t <= 1.1)].max()
