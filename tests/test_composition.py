import copy

import numpy as np
import pytest

from conftest import synthetic_analysis
from test_timeline import library, check_invariants
from r6montage import composition, music, render, selection, timeline, config
from r6montage.fx import director


NEW_STYLES = ['clean_velocity', 'impact_phonk', 'dark_cinematic', 'competitive_highlights']


def test_silent_music_is_not_assigned_an_invented_tempo():
    with pytest.raises(ValueError, match='silent'):
        music.analyze_signal(np.zeros(22050, dtype=np.float32), 22050)


def test_suggested_window_contains_a_build_and_drop_and_is_in_bounds():
    a = synthetic_analysis(duration=90, drop=32)
    w = composition.suggest_windows(a, 30, {'climax_fraction': .5})[0]
    assert 0 <= w['start'] < 32 < w['end'] <= 90
    assert abs((32 - w['start']) / 30 - .5) < .2
    assert composition.suggest_windows(a, 200)[0]['end'] <= 90


@pytest.mark.parametrize('pid', NEW_STYLES)
@pytest.mark.parametrize('fps', [30, 60])
def test_new_styles_preserve_events_and_repeat_seed(pid, fps):
    p = config.load_preset(pid)
    a = synthetic_analysis()
    def make(seed):
        groups = selection.select_groups(library(), p, 30, seed=seed)
        return timeline.build_timeline(groups, a, p, target_s=30, fps=fps, width=1280, height=720, seed=seed)
    first, second = make(7), make(7)
    assert first.to_dict() == second.to_dict()
    assert len(first.kill_ids()) == len(set(first.kill_ids()))
    check_invariants(first)
    for seg in first.segments:
        assert all(timeline._src_to_out(seg.pieces, kt) is not None for kt in seg.shot['kill_times'])


def test_effect_motifs_are_budgeted_and_seeded():
    p = config.load_preset('impact_phonk')
    events = [{'t': t, 'streak': 5, 'anchor': True, 'energy': 1., 'drop': True, 'accent': 1., 'seed': seed}
              for t, seed in [(1., 0), (3., 1)]]
    d = director.ShotDirector(events, p['effects'], duration=5, fps=30, src_w=1920, src_h=1080)
    accents = {'flash', 'rotation', 'bloom', 'chromatic'}
    fired = [set(h.fired) & accents for h in d.hits]
    assert all(len(s) <= 2 for s in fired)
    assert fired[0] != fired[1]
    assert 'chromatic' in fired[0] and 'flash' in fired[1]


def test_zoom_peak_lands_on_the_impact_not_after_it():
    fx = config.load_preset('clean_velocity')['effects']
    fx = copy.deepcopy(fx)
    fx['shake']['enabled'] = False
    d = director.ShotDirector([{'t': 1., 'streak': 4, 'energy': 1.}], fx,
                              duration=3, fps=30, src_w=1920, src_h=1080)
    tt = np.arange(90) / 30
    assert np.argmax(d.raw_camera(tt).zoom) == 30


def test_disabled_beat_sync_does_not_snap_the_kill():
    p = config.load_preset('clean_velocity')
    p['effects']['beat_sync']['enabled'] = False
    a = synthetic_analysis()
    groups = selection.select_groups(library(), p, 30)
    tl = timeline.build_timeline(groups, a, p, target_s=30, fps=60, width=1280, height=720)
    assert any(min(abs(s.impact_frame / 60 - b) for b in tl.beats) > .04 for s in tl.segments)


def test_options_reject_nonfinite_intensity_and_bad_seed():
    for value in [float('nan'), -1, 2, 'maximum']:
        with pytest.raises(ValueError):
            render.RenderOptions.from_dict({'music_path': 'song.wav', 'intensity': value})
    with pytest.raises(ValueError):
        render.RenderOptions.from_dict({'music_path': 'song.wav', 'seed': -3})


def test_zero_intensity_disables_motion_light_freezes_and_speed_changes():
    p = render.effective_preset(render.RenderOptions('song.wav', preset='impact_phonk', intensity=0))
    assert not p['speed']['enabled']
    for name in ('speed_ramp','zoom','shake','flash','chromatic','freeze','beat_pulse','motion_blur'):
        assert not p['effects'][name]['enabled']


def test_cropped_cluster_counts_only_visible_kills():
    from test_scoring import kill
    ks = [kill(10000, 1, t=10.), kill(13000, 3, t=13.)]
    p = config.load_preset('aggressive_velocity')
    shot = selection.build_shots(ks, 4.)[0]
    layout = timeline._Layout(synthetic_analysis(duration=8, drop=4), p, 30, 0, 3, True)
    s = layout.place(shot, 0)
    if s is not None:
        assert len(s.shot['kill_ids']) == len(s.shot['kill_times']) == len(s.shot['kills_meta'])
        assert all(timeline._src_to_out(s.pieces, kt) is not None for kt in s.shot['kill_times'])


def test_story_grid_snapping_does_not_push_ace_past_the_drop():
    from test_scoring import kill
    p = config.load_preset('clean_velocity')
    a = synthetic_analysis(bpm=140., duration=60., drop=27.4286)
    ace_story = [kill(100000, 4, clip='ace4', play='ace', t=10.),
                 kill(140000, 5, clip='ace5', play='ace', t=10.)]
    ks = library(25) + ace_story
    gs = selection.select_groups(ks, p, 10)
    tl = timeline.build_timeline(gs, a, p, target_s=10, fps=60, width=1280, height=720)
    drop = tl.structure['climax']
    # Highest-scoring group's anchor is a 5K; use the highest-scored 5K present.
    ace = max((s for s in tl.segments if s.shot['streak'] == 5), key=lambda s:s.shot['score'])
    assert drop is not None
    assert abs(ace.impact_frame / 60 - drop) <= .51 / 60
