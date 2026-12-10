import numpy as np
import pytest
from scipy.signal import resample_poly

import make_test_track
from r6montage import music


@pytest.mark.parametrize("bpm,drop_bar", [(140, 9), (100, 9), (128, 13)])
def test_beats_downbeats_and_drop_match_ground_truth(bpm, drop_bar):
    audio, truth = make_test_track.build(bpm, bars=drop_bar + 12, drop_bar=drop_bar)
    mono = resample_poly(audio.mean(axis=1), 1, 2).astype(np.float32)  # 44.1 kHz -> 22.05 kHz
    a = music.analyze_signal(mono, music.SR)
    assert abs(a["bpm"] - bpm) < 1.0
    period = 60 / bpm
    true_beats = np.arange(0, a["duration"], period)
    errors = [np.min(np.abs(true_beats - b)) for b in a["beats"] if b < a["duration"] - 1]
    assert np.median(errors) < 0.015
    assert max(errors) < 0.05
    # Downbeats fall on bar starts (multiples of 4 beats).
    bar = 4 * period
    db_err = [abs(d / bar - round(d / bar)) * bar for d in a["downbeats"]]
    assert np.median(db_err) < 0.03
    assert a["drops"], "no drop detected"
    main = max(a["drops"], key=lambda d: d["strength"])["time"]
    assert abs(main - truth["drop_time"]) < period


def test_analysis_is_cached(tmp_path):
    audio, _ = make_test_track.build(120, bars=12, drop_bar=5)
    import soundfile as sf
    path = tmp_path / "song.wav"
    sf.write(path, audio, 44100)
    settings = {"cache_dir": str(tmp_path / "cache")}
    first = music.analyze(path, settings)
    cached = list((tmp_path / "cache" / "music").glob("*.json"))
    assert len(cached) == 1
    assert music.analyze(path, settings) == first
