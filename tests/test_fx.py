"""Acceptance gates for Effects Engine V2 (see docs/effects_v2_design.md §3)."""

import copy
import json

import numpy as np
import pytest

from r6montage.config import ROOT, deep_merge
from r6montage.fx import curves, director, processor, timemap
from r6montage.timeline import Segment, solve_pieces

FPS = 30
BASE = json.loads((ROOT / "presets" / "_base.json").read_text(encoding="utf-8"))
CFG = {"pre": 1.0, "ru": 1.7, "R": 0.35, "ss": 0.4, "sp": 0.3, "so": 0.4, "post": 1.0, "f": 0.3}


def make_segment(anchor=12.0, clip=30.0, P=2.4, Q=1.6, cfg=CFG, kills=None):
    pieces = solve_pieces(anchor, clip, P, Q, cfg)
    frames = int(round((P + Q) * FPS))
    kills = kills or [anchor]
    seg = Segment(index=0, shot={"kill_times": kills, "streak": 4}, video_path="x.mp4", clip_duration=clip,
                  cut_in=0, cut_out=frames, impact_frame=int(round(P * FPS)), pieces=pieces,
                  events=[{"t": P, "anchor": True, "streak": 4, "headshot": True, "energy": 0.9, "drop": True}])
    return seg


def effects(**over):
    fx = copy.deepcopy(BASE["effects"])
    return deep_merge(fx, over)


def all_off():
    fx = effects()
    for k, v in fx.items():
        if isinstance(v, dict) and "enabled" in v and k not in ("color_grade", "beat_sync", "transitions"):
            v["enabled"] = False
    return fx


# ----------------------------------------------------------------------------- time map

@pytest.mark.parametrize("anchor,clip", [(12.0, 30.0), (2.0, 30.0), (28.8, 30.0)])
def test_time_map_is_smooth_monotone_and_hits_the_kill(anchor, clip):
    seg = make_segment(anchor, clip)
    t_imp = seg.impact_frame / FPS
    tm = timemap.build(seg.pieces, fps=FPS, clip_duration=clip, t_impact=t_imp, s_impact=anchor,
                       ease="sine", ease_s=0.22)
    assert np.all(np.diff(tm.s) >= -1e-12)                       # never runs backwards
    assert abs(float(tm.source_time(t_imp)) - anchor) < 1e-4    # kill exactly on the beat frame
    assert tm.s.min() >= 0 and tm.s.max() <= clip
    dt = tm.t[1] - tm.t[0]
    accel = np.abs(np.diff(tm.v)) / dt
    # C1: speed changes over eased windows, never in one step (a step would be ~|Δv|/dt ≈ 1e3+).
    inner = accel[5:-5]
    assert inner.max() < 60, inner.max()


def test_unsmoothed_map_reproduces_v1_steps():
    seg = make_segment()
    tm = timemap.build(seg.pieces, fps=FPS, clip_duration=30, t_impact=2.4, s_impact=12.0, smooth=False)
    assert abs(float(tm.source_time(2.4)) - 12.0) < 1e-4


# ----------------------------------------------------------------------------- camera

def _plan(fx, seg=None):
    seg = seg or make_segment()
    return processor.plan_segment(seg, fx, BASE["speed"], fps=FPS, src_w=1920, src_h=1080)


def test_no_borders_under_heavy_shake_zoom_and_rotation():
    fx = effects(shake={"amplitude_px": 40, "rotation_deg": 2.0, "kick_px": 25, "min_intensity": 0},
                 rotation={"enabled": True, "degrees": 3.0, "min_intensity": 0},
                 zoom={"amount": 0.0, "min_intensity": 0})
    plan = _plan(fx)
    t = np.linspace(0, plan.frames / FPS, plan.frames * 4)
    cam = plan.director.camera(t)
    w2, h2 = 960, 540
    for i in range(len(t)):
        m = processor._affine(cam.zoom[i], cam.rot[i], cam.tx[i], cam.ty[i], 1920, 1080)
        inv = np.linalg.inv(np.vstack([m, [0, 0, 1]]))
        for x, y in ((0, 0), (1919, 0), (0, 1079), (1919, 1079)):
            sx, sy, _ = inv @ np.array([x, y, 1.0])
            assert -0.5 <= sx <= 1919.5 and -0.5 <= sy <= 1079.5, (i, sx, sy)


def test_camera_motion_is_smooth():
    plan = _plan(effects())
    t = np.arange(plan.frames) / FPS
    cam = plan.director.camera(t)
    # (a) No jitter: virtually no motion energy above fps/4 (aliasing shows up there).
    for x in (cam.tx, cam.ty):
        spec = np.abs(np.fft.rfft(np.pad(x - x.mean(), (0, 512)))) ** 2
        freqs = np.fft.rfftfreq(len(x) + 512, 1 / FPS)
        assert spec[freqs > curves.max_frequency_for(FPS) * 1.05].sum() < 0.05 * spec.sum()
    # (b) No snap when a hit starts: the onset accelerates over several frames.
    hit = int(round(plan.tm.t_impact * FPS))
    onset = np.abs(np.diff(cam.tx, 2))[hit - 4:hit + 1] + np.abs(np.diff(cam.ty, 2))[hit - 4:hit + 1]
    assert onset.max() <= 6.0, onset
    dz = np.abs(np.diff(cam.zoom))
    assert dz.max() < 0.06                                       # a punch, not a cut: <6 % per frame
    assert np.abs(np.diff(cam.rot)).max() <= 0.3


def test_shake_frequency_is_capped_below_frame_rate_quarter():
    fx = effects(shake={"freq_hz": 15, "min_intensity": 0})
    plan = _plan(fx)
    t = np.arange(plan.frames * 8) / (FPS * 8)
    x = plan.director.raw_camera(t).tx
    spec = np.abs(np.fft.rfft(x - x.mean()))
    freqs = np.fft.rfftfreq(len(x), 1 / (FPS * 8))
    assert freqs[np.argmax(spec)] <= curves.max_frequency_for(FPS) * 1.2


def test_director_scales_by_streak_and_respects_thresholds():
    fx = effects()
    weak = director.plan_hits([{"t": 1, "streak": 1, "anchor": True, "energy": 0.2}], fx)[0]
    ace = director.plan_hits([{"t": 1, "streak": 5, "anchor": True, "energy": 1.0, "drop": True}], fx)[0]
    assert ace.intensity > 2 * weak.intensity
    d_weak = director.ShotDirector([{"t": 1, "streak": 1, "anchor": True, "energy": 0.2}], fx, duration=3, fps=FPS,
                                   src_w=1920, src_h=1080)
    d_ace = director.ShotDirector([{"t": 1, "streak": 5, "anchor": True, "energy": 1.0, "drop": True}], fx,
                                  duration=3, fps=FPS, src_w=1920, src_h=1080)
    assert "flash" not in d_weak.hits[0].fired and "shake" not in d_weak.hits[0].fired
    assert {"flash", "shake", "zoom"} <= set(d_ace.hits[0].fired)


def test_rapid_kills_are_not_stacked_at_full_strength():
    fx = effects()
    hits = director.plan_hits([{"t": 1.0, "streak": 3, "anchor": False}, {"t": 1.2, "streak": 4, "anchor": True}], fx)
    alone = director.plan_hits([{"t": 1.2, "streak": 4, "anchor": True}], fx)[0]
    assert hits[1].intensity < alone.intensity


# ----------------------------------------------------------------------------- frames

class FakeSource:
    def __init__(self, frames):
        self.frames = frames

    def get(self, i):
        return self.frames[min(max(i, 0), len(self.frames) - 1)]

    def release_before(self, i):
        pass


def _fake_frames(n=200, w=1920, h=1080):
    rng = np.random.default_rng(3)
    base = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
    return [np.roll(base, i * 7, axis=1) for i in range(n)]


def test_all_effects_off_is_bit_exact_identity():
    seg = make_segment(cfg={**CFG, "ru": 1.0, "R": 0.0, "ss": 1.0, "sp": 0.0, "so": 0.0, "f": 0.0})
    plan = _plan(all_off(), seg)
    frames = _fake_frames()
    r = processor.FrameRenderer(plan, 1920, 1080)
    for n in (0, 10, plan.frames // 2, plan.frames - 1):
        out = r.render(FakeSource(frames), n)
        idx = int(np.floor((plan.tm.source_time(n / FPS) - plan.s0) * plan.src_fps + 1e-6))
        assert np.array_equal(out, frames[idx]), n


def test_exposure_flash_keeps_blacks_black():
    lut = processor._exposure_lut(1.5, 0)
    assert lut[0] == 0 and lut[8] < 20            # blacks are multiplied, not lifted
    assert lut[255] == 255 and lut[128] > 160     # mids brighten, highlights roll off to white
    assert np.all(np.diff(lut.astype(int)) >= 0)


# ----------------------------------------------------------------------------- audio

def test_audio_is_retimed_with_the_picture(monkeypatch):
    seg = make_segment()                     # includes a 0.3 s freeze at the kill
    plan = _plan(effects(freeze={"enabled": True}), seg)
    sr = processor.AUDIO_SR
    a0 = max(plan.s0 - 0.1, 0.0)

    def fake_decode(path, idx, start, duration):
        x = np.zeros((int((duration + 1) * sr), 2), np.float32)
        k = int(round((12.0 - start) * sr))           # a click at the kill's source time
        x[k:k + 48] = 1.0
        return x

    monkeypatch.setattr(processor, "_decode_audio", fake_decode)
    out = processor.render_audio(plan, "x.mp4", [{"audio_index": 0, "gain_db": 0}], "varispeed")
    peak_t = np.argmax(np.abs(out[:, 0])) / sr
    assert abs(peak_t - seg.impact_frame / FPS) <= 0.010     # within 10 ms of the kill frame
    assert len(out) == int(round(plan.frames / FPS * sr))


@pytest.mark.parametrize("freeze_s", [0.0, 0.3])
def test_kill_sound_lands_on_impact_frame(monkeypatch, freeze_s):
    seg = make_segment(cfg={**CFG, "f": freeze_s})
    plan = _plan(effects(freeze={"enabled": freeze_s > 0}), seg)
    sr = processor.AUDIO_SR

    def fake_decode(path, idx, start, duration):
        x = np.zeros((int((duration + 1) * sr), 2), np.float32)
        k = int(round((12.0 - start) * sr))
        x[k:k + 48] = 1.0
        return x

    monkeypatch.setattr(processor, "_decode_audio", fake_decode)
    out = processor.render_audio(plan, "x.mp4", [{"audio_index": 0, "gain_db": 0}], "varispeed")
    assert abs(np.argmax(np.abs(out[:, 0])) / sr - seg.impact_frame / FPS) <= 0.010


def test_freeze_holds_the_kill_frame():
    seg = make_segment()
    tm = timemap.build(seg.pieces, fps=FPS, clip_duration=30, t_impact=seg.impact_frame / FPS, s_impact=12.0)
    hold = [p for p in seg.pieces if p.kind == "freeze" and abs(p.src_start - 12.0) < 1e-6][0]
    mid = (hold.out_start + hold.out_end) / 2
    assert abs(float(tm.source_time(mid)) - 12.0) < 0.5 / 30


@pytest.mark.parametrize("freq", [3.5, 6.0, 15.0])
def test_shake_never_vanishes_or_aliases(freq):
    fx = effects(shake={"freq_hz": freq, "min_intensity": 0})
    plan = _plan(fx)
    t = np.arange(plan.frames) / FPS
    cam = plan.director.raw_camera(t)
    assert np.abs(cam.ty).max() > 2 and np.abs(cam.tx).max() > 2
    for x in (cam.tx, cam.ty):
        spec = np.abs(np.fft.rfft(np.pad(x - x.mean(), (0, 512)))) ** 2
        freqs = np.fft.rfftfreq(len(x) + 512, 1 / FPS)
        assert spec[freqs > curves.max_frequency_for(FPS) * 1.05].sum() < 0.08 * spec.sum()


def test_freeze_ring_out_does_not_replay_the_shot_at_full_level(monkeypatch):
    seg = make_segment()                                  # 0.3 s freeze at the kill (source 12.0)
    plan = _plan(effects(freeze={"enabled": True}), seg)
    sr = processor.AUDIO_SR

    def fake_decode(path, idx, start, duration):
        x = np.zeros((int((duration + 1) * sr), 2), np.float32)
        k = int(round((12.0 - start) * sr))
        x[k:k + 48] = 1.0
        return x

    monkeypatch.setattr(processor, "_decode_audio", fake_decode)
    out = np.abs(processor.render_audio(plan, "x.mp4", [{"audio_index": 0, "gain_db": 0}], "varispeed")[:, 0])
    t_imp = seg.impact_frame / FPS
    first = out[: int((t_imp + 0.05) * sr)].max()
    later = out[int((t_imp + 0.05) * sr):].max()
    assert first > 0.9 and later < 0.3 * first          # any replay after the freeze is quiet
