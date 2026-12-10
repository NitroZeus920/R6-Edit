"""Effect Lab: preset inheritance, safe saving, single-shot layout and identity 'before' plans."""

import json

import numpy as np
import pytest

from r6montage import config, lab
from r6montage.fx import processor
from r6montage.selection import Shot
from r6montage.library import Source

FPS = 30


class K:
    def __init__(self, i, streak=1, hs=False):
        self.kill_id, self.streak, self.headshot, self.label = str(i), streak, hs, "Kill"
        self.operator, self.map, self.epoch_ms = "Ash", "Bank", 1_700_000_000_000 + i

    @property
    def date(self):
        return "2026-12-01"

    def source_for(self, clip_id):
        return Source(clip_id, 'x.mp4', 12., False, 30.)


def shot(kill_times=(12.0,), clip=30.0, streak=1):
    kills = [K(i, streak if i == len(kill_times) - 1 else 1, hs=i == 0) for i in range(len(kill_times))]
    return Shot(shot_id="s1", kills=kills, clip_id="c1", video_path="x.mp4", kill_times=list(kill_times),
                clip_duration=clip, play_id="p1")


@pytest.fixture
def preset_dir(tmp_path, monkeypatch):
    for f in config.PRESET_DIR.glob("*.json"):
        if not f.stem.startswith("user_"):
            (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(config, "PRESET_DIR", tmp_path)
    return tmp_path


# ----------------------------------------------------------------------------- presets

def test_extends_chain_merges_base_then_parent_then_child(preset_dir):
    (preset_dir / "user_mine.json").write_text(json.dumps({
        "name": "Mine", "description": "", "extends": "cinematic",
        "effects": {"zoom": {"amount": 0.2}}}), encoding="utf-8")
    p = config.load_preset("user_mine")
    cine = config.load_preset("cinematic")
    assert p["effects"]["zoom"]["amount"] == 0.2
    assert p["effects"]["zoom"]["release_s"] == cine["effects"]["zoom"]["release_s"]  # from the parent
    assert p["grade"] == cine["grade"]
    assert p["custom"] and "user_mine" in config.list_presets()


def test_circular_extends_is_rejected_and_hidden(preset_dir):
    (preset_dir / "user_a.json").write_text(json.dumps({"name": "a", "description": "", "extends": "user_b"}))
    (preset_dir / "user_b.json").write_text(json.dumps({"name": "b", "description": "", "extends": "user_a"}))
    with pytest.raises(ValueError):
        config.load_preset("user_a")
    assert "user_a" not in config.list_presets()          # never takes the preset list down


def test_save_preset_validates_and_never_touches_builtins(preset_dir):
    before = (preset_dir / "cinematic.json").read_text(encoding="utf-8")
    r = lab.save_preset("../../Cinematic", "", "cinematic", {"effects": {"flash": {"enabled": True}}})
    assert r["id"] == "user_cinematic" and (preset_dir / "user_cinematic.json").is_file()
    assert (preset_dir / "cinematic.json").read_text(encoding="utf-8") == before
    with pytest.raises(FileExistsError):
        lab.save_preset("cinematic", "", "cinematic", {})
    lab.save_preset("cinematic", "v2", "cinematic", {}, overwrite=True)
    with pytest.raises(ValueError):
        lab.save_preset("///", "", "cinematic", {})
    saved = config.load_preset("user_cinematic")
    assert saved["extends"] == "cinematic" and saved["custom"]


def test_saving_from_a_custom_preset_keeps_the_builtin_root(preset_dir):
    lab.save_preset("First", "", "dark_phonk", {"effects": {"zoom": {"amount": 0.05}}})
    lab.save_preset("Second", "", "user_first", {"effects": {"shake": {"amplitude_px": 3}}})
    p = config.load_preset("user_second")
    assert p["extends"] == "dark_phonk"
    assert p["effects"]["zoom"]["amount"] == 0.05 and p["effects"]["shake"]["amplitude_px"] == 3


def test_delete_only_custom(preset_dir):
    with pytest.raises(ValueError):
        lab.delete_preset("cinematic")
    with pytest.raises(ValueError):
        lab.delete_preset("user_../x")


# ----------------------------------------------------------------------------- segment + plans

def _plan(seg, preset):
    return processor.plan_segment(seg, preset["effects"], preset["speed"], fps=FPS, src_w=1920, src_h=1080)


@pytest.mark.parametrize("base", ["aggressive_velocity", "cinematic", "clean_competitive", "dark_phonk",
                                  "minimal_beat_sync"])
def test_segment_puts_the_kill_on_the_planned_frame(base):
    p = lab.effective_preset(base, {})
    s = shot((10.5, 12.0), streak=4)
    seg = lab.build_segment(s, p, fps=FPS)
    plan = _plan(seg, p)
    assert abs(float(plan.tm.source_time(seg.impact_frame / FPS)) - 12.0) < 0.5 / FPS
    assert seg.pieces[0].out_start == 0 and abs(seg.pieces[-1].out_end - seg.frames / FPS) < 1e-6
    assert len(seg.events) == 2 and seg.events[-1]["anchor"]
    curves = plan.curves()
    assert len(curves["t"]) == seg.frames and len(curves["zoom"]) == seg.frames


def test_before_plan_is_identity_on_the_same_window():
    p = lab.effective_preset("dark_phonk", {})
    s = shot((12.0,), streak=5)
    frames = lab.layout(s, p, FPS)
    seg = lab.build_segment(s, lab.before_preset(p), fps=FPS, frames=frames, energy=1.0, drop=True)
    plan = _plan(seg, lab.before_preset(p))
    t = np.arange(seg.frames) / FPS
    cam, light = plan.director.camera(t), plan.director.light(t)
    assert seg.impact_frame == frames[0] and seg.frames == frames[1]
    assert np.all(cam.zoom == 1.0) and not np.any(cam.tx) and not np.any(cam.rot)
    assert all(not np.any(v) for v in light.values())
    assert np.allclose(plan.tm.speed(t[2:-2]), 1.0, atol=1e-6) and plan.shutter == 0
    assert abs(float(plan.tm.source_time(seg.impact_frame / FPS)) - 12.0) < 0.5 / FPS


def test_overrides_reach_the_plan():
    s = shot((12.0,), streak=5)
    p = lab.effective_preset("clean_competitive", {"effects": {"shake": {"enabled": True, "min_intensity": 0,
                                                                         "amplitude_px": 20}}})
    plan = _plan(lab.build_segment(s, p, fps=FPS), p)
    assert "shake" in plan.director.hits[-1].fired


def test_kill_index_previews_an_earlier_kill():
    s = shot((10.0, 11.0, 12.0), streak=3)

    p = lab.effective_preset("aggressive_velocity", {})
    import r6montage.selection as sel
    orig = sel.build_shots
    sel.build_shots = lambda kills, gap: [s]
    try:
        sub = lab.find_shot([], p, "s1", 1)
    finally:
        sel.build_shots = orig
    assert sub.kill_times == [10.0, 11.0] and sub.anchor_time == 11.0


def test_beat_grid_passes_through_the_impact():
    seg = lab.build_segment(shot(), lab.effective_preset("aggressive_velocity", {}), fps=FPS)
    beats, energy = lab.beat_grid(seg, FPS, 120, 0.9)
    assert any(abs(b - seg.impact_frame / FPS) < 1e-3 for b in beats)
    assert np.allclose(np.diff(beats), 0.5, atol=1e-3) and energy == [0.9] * len(beats)


def test_schema_paths_exist_in_base_preset():
    base = config.load_preset("aggressive_velocity")
    for card in lab.schema()["controls"]:
        if card["toggle"]:
            assert card["toggle"][1] in base[card["toggle"][0]], card["id"]
        for c in card["params"]:
            section = base[c["path"][0]]
            if len(c["path"]) == 3:
                assert c["path"][1] in section, c["path"]


@pytest.mark.parametrize("bad", ["..\\other\\private", "../x", "a/b", "", "user_x.json"])
def test_preset_ids_cannot_escape_the_preset_folder(bad):
    with pytest.raises(FileNotFoundError):
        config.load_preset(bad)


def test_preview_cache_key_tracks_every_render_input():
    p = lab.effective_preset("aggressive_velocity", {})
    s = shot()
    seg = lab.build_segment(s, p, fps=FPS)
    spec = lab._spec({"shot_id": "s1"})
    k = lab._key(spec, p, seg, [{"audio_index": 1, "gain_db": 0}], "amf", False)
    p2 = lab.effective_preset("aggressive_velocity", {})
    p2["audio"]["game_gain_db"] -= 3
    p3 = lab.effective_preset("aggressive_velocity", {})
    p3["pacing"]["context_pre_s"] += 0.5
    seg3 = lab.build_segment(s, p3, fps=FPS)
    assert k != lab._key(spec, p2, seg, [{"audio_index": 1, "gain_db": 0}], "amf", False)
    assert k != lab._key(spec, p3, seg3, [{"audio_index": 1, "gain_db": 0}], "amf", False)
    assert k != lab._key(spec, p, seg, [{"audio_index": 1, "gain_db": 0}], "cpu", False)
    assert k != lab._key(spec, p, seg, [{"audio_index": 1, "gain_db": 0}], "amf", True)
    assert k == lab._key(spec, p, seg, [{"audio_index": 1, "gain_db": 0}], "amf", False)


def test_lab_refuses_v1_engine_presets(preset_dir):
    (preset_dir / "user_old.json").write_text(json.dumps({"name": "Old", "description": "", "engine": "v1"}))
    with pytest.raises(ValueError):
        lab.effective_preset("user_old", {})
