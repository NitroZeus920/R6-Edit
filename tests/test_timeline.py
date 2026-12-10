import pytest

from conftest import synthetic_analysis
from r6montage import selection, timeline
from r6montage.config import deep_merge, list_presets, load_preset
from test_scoring import kill


def library(n=40):
    ks = []
    for i in range(n):
        streak = 5 if i == 7 else (4 if i % 9 == 0 else 1 + i % 3)
        ks.append(kill(10_000_000 * (i + 1), streak, headshot=i % 2 == 0, op=["Ash", "Doc", "Sledge", "Deimos"][i % 4],
                       map_=["Bank", "Villa"][i % 2], clip=f"c{i}", t=9.5 + (i % 3), dur=30.0 + i % 5, play=f"p{i}"))
    return ks


def build(preset, target=40, fps=30, w=1920, h=1080, analysis=None):
    analysis = analysis or synthetic_analysis()
    groups = selection.select_groups(library(), preset, target)
    return timeline.build_timeline(groups, analysis, preset, target_s=target, fps=fps, width=w, height=h), analysis


def check_invariants(tl, beat_sync=True):
    fps = tl.fps
    assert tl.segments[0].cut_in == 0
    for a, b in zip(tl.segments, tl.segments[1:]):
        assert a.cut_out == b.cut_in                        # no gaps, no overlaps
        assert b.transition_in["frames"] == a.tail + b.head  # handles match the transition
    assert tl.segments[-1].cut_out == tl.duration_frames
    for s in tl.segments:
        total = sum(p.out_end - p.out_start for p in s.pieces)
        assert abs(total * fps - s.frames) < 1e-3          # pieces fill the segment exactly
        for p in s.pieces:
            assert -1e-6 <= p.src_start <= p.src_end <= s.clip_duration + 1e-6
            assert p.out_end >= p.out_start
        assert s.cut_in < s.impact_frame < s.cut_out
        if beat_sync:
            beats = [b * fps for b in tl.beats]
            assert min(abs(s.impact_frame - b) for b in beats) <= 0.5 + 1e-6   # kill lands on a beat
        for ev in s.events:
            assert 0 <= ev["t"] <= s.frames / fps


@pytest.mark.parametrize("preset_id", list(list_presets()))
def test_every_preset_builds_a_valid_timeline(preset_id):
    tl, _ = build(load_preset(preset_id))
    check_invariants(tl, beat_sync=load_preset(preset_id)["effects"]["beat_sync"]["enabled"])
    assert abs(tl.duration - 40) < 2.5


def test_best_play_lands_on_the_drop():
    tl, analysis = build(load_preset("aggressive_velocity"))
    drop = analysis["drops"][0]["time"] - tl.music["start"]
    ace = next(s for s in tl.segments if s.shot["streak"] == 5)
    assert abs(ace.impact_frame / tl.fps - drop) < 1 / tl.fps


def test_cuts_follow_the_grid():
    tl, analysis = build(load_preset("minimal_beat_sync"))
    beats = [b * tl.fps for b in tl.beats]
    for s in tl.segments[1:]:
        assert min(abs(s.cut_in - b) for b in beats) <= 0.5 + 1e-6


def test_without_beat_sync_and_at_60fps_vertical():
    preset = deep_merge(load_preset("cinematic"), {"effects": {"beat_sync": {"enabled": False}}})
    tl, _ = build(preset, fps=60, w=1080, h=1920)
    check_invariants(tl, beat_sync=False)
    assert (tl.width, tl.height, tl.fps) == (1080, 1920, 60)


@pytest.mark.parametrize("anchor,clip_dur", [(0.3, 20.0), (19.8, 20.0), (5.0, 5.4)])
def test_solve_pieces_never_leaves_the_clip(anchor, clip_dur):
    cfg = {"pre": 1.0, "ru": 1.8, "R": 0.3, "ss": 0.3, "sp": 0.3, "so": 0.4, "post": 1.2, "f": 0.3}
    pieces = timeline.solve_pieces(anchor, clip_dur, 2.0, 1.5, cfg)
    assert abs(pieces[-1].out_end - 3.5) < 1e-9
    for p in pieces:
        assert -1e-9 <= p.src_start <= p.src_end <= clip_dur + 1e-9


def test_badges_for_multikills():
    tl, _ = build(load_preset("dark_phonk"))
    labels = {b["label"] for b in tl.badges}
    assert "ACE" in labels


def test_not_enough_clips_shortens_with_warning():
    preset = load_preset("cinematic")
    groups = selection.select_groups(library(3), preset, 120)
    tl = timeline.build_timeline(groups, synthetic_analysis(duration=200, drop=40), preset, target_s=120, fps=30,
                                 width=1920, height=1080)
    assert tl.warnings and tl.duration < 120
    check_invariants(tl)
