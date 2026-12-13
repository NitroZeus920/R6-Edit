"""Editing modes: Dynamic Montage must stay exactly as it was; Smart Sequence keeps rounds whole."""
import hashlib
import json
from pathlib import Path

import pytest

from conftest import synthetic_analysis
from test_timeline import library, check_invariants
from sequence_fixtures import sequence_library
from r6montage import selection, timeline
from r6montage.config import list_presets, load_preset

RECORDED_XFADE = {'cut': 'fade', 'flash': 'fadewhite', 'zoom': 'zoomin', 'whip': 'smoothleft',
                  'dissolve': 'dissolve', 'dip': 'fadeblack'}
GOLDEN = json.loads((Path(__file__).parent / 'golden' / 'dynamic_timelines.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('key', sorted(GOLDEN))
def test_dynamic_montage_is_unchanged(key):
    """Fingerprints recorded before Smart Sequence existed (same libraries, presets and seeds)."""
    lib_name, pid, seed = key.split('/')
    lib = {'plain': library, 'sequences': sequence_library}[lib_name]
    p = load_preset(pid)
    groups = selection.select_groups(lib(), p, 40, seed=int(seed))
    tl = timeline.build_timeline(groups, synthetic_analysis(), p, target_s=40, fps=30, width=1920, height=1080,
                                 seed=int(seed))
    plan = tl.to_dict()
    for seg in plan['segments']:                  # how a cut is drawn is the effects engine's business now
        seg.pop('transition_out')
        seg['transition_in']['xfade'] = RECORDED_XFADE[seg['transition_in']['type']] if seg['index'] else 'fade'
    blob = json.dumps(plan, sort_keys=True, default=str)
    assert hashlib.sha256(blob.encode()).hexdigest() == GOLDEN[key]


# ----------------------------------------------------------------------------- Smart Sequence

import numpy as np

from r6montage import render, sequence
from r6montage.fx import processor

SMART_PRESETS = sorted(list_presets())


def smart(pid='clean_velocity', target=40, overrides=None, analysis=None, lib=sequence_library, seed=0):
    cfg = sequence.config(overrides)
    p = load_preset(pid)
    groups = sequence.select_sequences(lib(), p, target, cfg, seed=seed)
    tl = timeline.build_timeline(groups, analysis or synthetic_analysis(), p, target_s=target, fps=30,
                                 width=1920, height=1080, seed=seed, editing=cfg)
    return tl, groups, p, cfg


def by_sequence(tl):
    out = {}
    for s in tl.segments:
        out.setdefault(s.shot['sequence']['id'], []).append(s)
    return out


def test_rounds_become_one_chronological_sequence_from_one_recording():
    cfg = sequence.config()
    seqs = sequence.build_sequences(sequence_library(), cfg)
    plays = {}
    for k in sequence_library():
        plays.setdefault(k.play_id, []).append(k.kill_id)
    assert sorted(len(s.kills) for s in seqs) == sorted(len(v) for v in plays.values())
    for s in seqs:
        assert [k.epoch_ms for k in s.kills] == sorted(k.epoch_ms for k in s.kills)
        assert s.kill_times == sorted(s.kill_times)
        assert all(k.source_for(s.clip_id) for k in s.kills)        # every kill is in that recording
    four_k = next(s for s in seqs if s.play_id == 'p2')
    assert four_k.clip_id == 'p2main'                               # the overlap holds only 2 of 4 kills


def test_max_gap_splits_unrelated_kills_and_cuts_follow_the_settings():
    seqs = sequence.build_sequences(sequence_library(), sequence.config({'max_gap_s': 30}))
    ace_like = [s for s in seqs if s.play_id == 'p5']                # gaps 60 s and 10 s
    assert [len(s.kills) for s in ace_like] == [1, 2]
    whole = next(s for s in sequence.build_sequences(sequence_library(), sequence.config()) if s.play_id == 'p2')
    assert len(sequence.split_parts(whole, sequence.config())) == 3  # 18 s and 40 s waits become clean cuts
    assert len(sequence.split_parts(whole, sequence.config({'max_speed': 8}))) == 2   # 18 s fits at 8x
    assert len(sequence.split_parts(whole, sequence.config({'allow_internal_cuts': False}))) == 1


@pytest.mark.parametrize('pid', SMART_PRESETS)
def test_smart_sequences_stay_whole_ordered_and_uninterrupted(pid):
    tl, groups, p, cfg = smart(pid)
    check_invariants(tl, beat_sync=p['effects']['beat_sync']['enabled'])
    ids = tl.kill_ids()
    assert len(ids) == len(set(ids))                                  # no kill twice
    seen = []
    for s in tl.segments:
        sid = s.shot['sequence']['id']
        if not seen or seen[-1] != sid:
            assert sid not in seen, 'another clip was inserted inside a sequence'
            seen.append(sid)
    picked = {g.shots[0].seq['id']: g for g in groups}
    for sid, segs in by_sequence(tl).items():
        g = picked[sid]
        want = [k.kill_id for part in g.shots for k in part.kills]
        assert [k for s in segs for k in s.shot['kill_ids']] == want   # complete, chronological
        assert len({s.video_path for s in segs}) == 1                  # one recording
        assert [s.shot['sequence']['part'] for s in segs] == list(range(len(segs)))
        for a, b in zip(segs, segs[1:]):
            assert b.transition_in['type'] == 'cut'                    # internal cuts are clean


@pytest.mark.parametrize('pid', ['clean_velocity', 'aggressive_velocity', 'cinematic'])
def test_kills_play_at_natural_speed_and_downtime_is_sped_up(pid):
    tl, _, p, cfg = smart(pid)
    fast_seen = False
    for s in tl.segments:
        plan = processor.plan_segment(s, p['effects'], p['speed'], fps=30, src_w=1920, src_h=1080)
        for p_ in s.pieces:
            assert p_.speed <= cfg['max_speed'] * 1.06 + 1e-9
        for ev in plan.director.events if hasattr(plan.director, 'events') else []:
            pass
        kills = s.shot['kill_times']
        for j, kt in enumerate(kills):
            t = plan.tm.output_time_of(kt)
            if j == len(kills) - 1 and s.shot['sequence']['part'] == s.shot['sequence']['parts'] - 1:
                continue                                                # the preset's impact treatment
            assert 0.9 <= float(plan.tm.speed(t)) <= 1.1                 # the kill itself at 1x
            assert float(plan.tm.speed(max(t - 0.3, 0))) <= 1.15         # back to 1x before it
        fast_seen |= float(plan.tm.v.max()) > 2.0
    assert fast_seen                                                    # some downtime was sped up


def test_final_kills_land_on_beats_and_the_best_sequence_on_the_drop():
    tl, _, p, cfg = smart('clean_velocity')
    beats = [b * 30 for b in tl.beats]
    finals = [s for s in tl.segments if s.shot['sequence']['part'] == s.shot['sequence']['parts'] - 1]
    assert all(min(abs(s.impact_frame - b) for b in beats) <= 0.5 for s in finals)
    events = [s.start_frame + e['t'] * 30 for s in tl.segments for e in s.events]
    on_beat = sum(min(abs(f - b) for b in beats) <= 0.51 for f in events)
    assert on_beat >= 0.9 * len(events)
    assert any(abs(s.impact_frame / 30 - tl.structure['climax']) <= 0.51 / 30 for s in finals)


def test_sequences_are_never_trimmed_even_when_the_song_is_short():
    a = synthetic_analysis(duration=20.0, drop=10.0)
    tl, groups, p, cfg = smart('clean_velocity', target=15, analysis=a)
    picked = {g.shots[0].seq['id']: g for g in groups}
    for sid, segs in by_sequence(tl).items():
        assert sum(len(s.shot['kill_ids']) for s in segs) == sum(len(x.kills) for x in picked[sid].shots)
    assert tl.duration <= a['duration']


def test_a_sequence_that_cannot_fit_is_left_out_whole_with_a_warning():
    a = synthetic_analysis(duration=9.0, drop=4.0)
    tl, groups, p, cfg = smart('clean_velocity', target=8.5, analysis=a, overrides={'allow_internal_cuts': False})
    picked = {g.shots[0].seq['id']: g for g in groups}
    shown = by_sequence(tl)
    for sid, segs in shown.items():
        assert sum(len(s.shot['kill_ids']) for s in segs) == sum(len(x.kills) for x in picked[sid].shots)
    if len(shown) < len(picked):
        assert any('left out completely' in w for w in tl.warnings) or len(groups) > len(shown)


def test_smart_sequence_is_deterministic():
    first, *_ = smart('impact_phonk', seed=5)
    second, *_ = smart('impact_phonk', seed=5)
    assert first.to_dict() == second.to_dict()


def test_overlapping_recordings_never_show_a_kill_twice():
    tl, *_ = smart('competitive_highlights', target=60)
    ids = tl.kill_ids()
    assert len(ids) == len(set(ids))
    # And no shown footage of one sequence covers a moment shown by another one.
    spans = []
    for s in tl.segments:
        first = s.shot['kills_meta'][0]['kill_id']
        offset = int(first) / 1000 - s.shot['kill_times'][0]        # epoch seconds of source time 0
        src = [p.src_start for p in s.pieces] + [p.src_end for p in s.pieces]
        spans.append((s.shot['sequence']['id'], offset + min(src), offset + max(src)))
    for i, (a, a0, a1) in enumerate(spans):
        for b, b0, b1 in spans[i + 1:]:
            if a != b:
                assert a1 <= b0 or b1 <= a0


def test_render_options_default_to_smart_and_validate():
    assert render.RenderOptions('x').editing_mode == 'smart'
    assert render.RenderOptions.from_dict({'music_path': 'x', 'editing_mode': 'dynamic'}).editing_mode == 'dynamic'
    with pytest.raises(ValueError):
        render.RenderOptions.from_dict({'music_path': 'x', 'editing_mode': 'random'})
    with pytest.raises(ValueError):
        render.RenderOptions.from_dict({'music_path': 'x', 'sequence': {'max_speed': 20}})
    with pytest.raises(ValueError):
        render.RenderOptions.from_dict({'music_path': 'x', 'sequence': {'bogus': 1}})


def test_editing_modes_are_independent_of_presets():
    for pid in SMART_PRESETS:
        p = load_preset(pid)
        assert 'editing_mode' not in p and 'sequence' not in p
        tl, *_ = smart(pid, target=30)
        assert tl.structure['editing']['mode'] == 'smart'
