import numpy as np

from r6montage import killsync
from test_timeline import build
from r6montage.config import list_presets, load_preset

import pytest


def _marker(n_frames=60, at=(20,), length=7, diag=40, total=60):
    t, d = np.zeros(n_frames, int), np.zeros(n_frames, int)
    for a in at:
        t[a:a + length], d[a:a + length] = total, diag
    return t, d


def test_x_marker_onsets_are_found_and_blobs_are_ignored():
    t, d = _marker(at=(10, 40))
    assert killsync.marker_onsets(t, d) == [10, 40]
    flash_t, flash_d = _marker(at=(10,), diag=60, total=900)     # muzzle flash / fire: a blob, not an X
    assert killsync.marker_onsets(flash_t, flash_d) == []
    short_t, short_d = _marker(at=(10,), length=2)                # a 2-frame flicker
    assert killsync.marker_onsets(short_t, short_d) == []


def test_a_whole_recording_shift_needs_two_kills_to_agree():
    assert killsync.recording_offset([[1.13], [1.17], [1.167]]) == (1.13, 3)
    assert killsync.recording_offset([[0.0], [1.2], [0.03]])[0] == 0.0     # Medal right, one stray marker
    assert killsync.recording_offset([[1.2], [], [-0.8]])[0] == 0.0       # two kills disagree: no shift
    assert killsync.recording_offset([[2.133]])[0] == 2.133               # lone kill, lone marker
    assert killsync.recording_offset([[-2.4, 1.1]])[0] == 0.0            # lone kill, two markers: ambiguous


def test_correct_snaps_each_kill_and_keeps_unmeasured_ones_on_the_recording_offset():
    times = [9.9, 20.4, 47.9]
    fixed, how, offset = killsync.correct(times, [[1.8], [1.833], [-2.0]])
    assert offset == 1.8
    assert fixed == [11.7, 22.233, 49.7] and how == ["marker", "marker", "recording"]
    fixed, how, offset = killsync.correct([5.0], [[]])
    assert (fixed, how, offset) == ([5.0], ["medal"], 0.0)


@pytest.mark.parametrize("pid", sorted(list_presets()))
def test_every_kill_stays_on_screen_after_it_happens(pid):
    tl, _ = build(load_preset(pid))
    for s in tl.segments[:-1]:                   # the very last shot may end with the song
        assert (s.cut_out - s.impact_frame) / tl.fps >= 0.75 - 1 / tl.fps
