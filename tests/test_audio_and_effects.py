import numpy as np

from r6montage import audio_mix, effects
from r6montage.timeline import Piece

SR = audio_mix.SR


def sine(freq=1000, seconds=5, amp=1.0):
    t = np.arange(int(SR * seconds)) / SR
    x = amp * np.sin(2 * np.pi * freq * t)
    return np.stack([x, x], axis=1)


def test_lufs_reference_tone():
    # BS.1770: a 0 dBFS 1 kHz sine in one channel reads -3.01 LUFS; in both channels +3.01 dB.
    mono = sine()[:, :1]
    assert abs(audio_mix.lufs(np.hstack([mono, np.zeros_like(mono)])) - (-3.01)) < 0.1
    # Half amplitude (-6.02 dB) in both channels: -3.01 - 6.02 + 3.01 = -6.02 LUFS.
    assert abs(audio_mix.lufs(sine(amp=0.5)) - (-6.02)) < 0.1


def test_limiter_never_exceeds_ceiling():
    x = sine(amp=2.5)
    y = audio_mix.limiter(x, -1.0)
    assert np.max(np.abs(y)) <= audio_mix.db(-1.0) + 1e-9


def test_mix_hits_target_without_clipping():
    rng = np.random.default_rng(1)
    music = sine(220, 10, 0.6) + 0.05 * rng.standard_normal((SR * 10, 2))
    game = np.zeros_like(music)
    for t in (2.0, 5.0, 8.0):
        i = int(t * SR)
        game[i:i + 2000] = rng.standard_normal((2000, 2)) * 0.9   # gunshots
    out, stats = audio_mix.mix(game, music, [2.0, 5.0, 8.0],
                               {"target_lufs": -14, "true_peak_db": -1.0, "game_gain_db": -5,
                                "kill_boost_db": 5, "duck_db": 6})
    assert stats["true_peak_db"] <= -1.8
    assert abs(stats["lufs"] - (-14)) < 1.5
    assert out.dtype == np.float32 and len(out) == len(music)


def _eval_retime(expr, T):
    import re
    py = expr.replace("T", "_T")
    py = re.sub(r"if\(lt\(", "_if(_lt(", py)
    return eval(py, {"_T": T, "_if": lambda c, a, b: a if c else b, "_lt": lambda a, b: a < b})


def test_retime_expression_matches_pieces():
    pieces = [Piece("normal", 5.0, 6.0, 0.0, 1.0), Piece("slow", 6.0, 6.3, 1.0, 2.0),
              Piece("freeze", 6.3, 6.3, 2.0, 2.4), Piece("normal", 6.3, 7.5, 2.4, 3.4)]
    expr = effects.retime_expr(pieces, s0=4.0, head_hold=0.0)
    assert abs(_eval_retime(expr, 1.5) - 0.5) < 1e-6        # src 5.5 -> out 0.5 (normal)
    assert abs(_eval_retime(expr, 2.15) - 1.5) < 1e-6       # src 6.15 -> middle of the slow part
    assert abs(_eval_retime(expr, 2.3) - 2.4) < 1e-6        # after the freeze, time jumps by 0.4 s
    assert abs(_eval_retime(expr, 3.5) - 3.4) < 1e-4


def test_motion_blur_only_on_fast_pieces():
    pieces = [Piece("normal", 1.0, 2.0, 0.0, 1.0), Piece("ramp", 2.0, 2.6, 1.0, 1.3)]
    assert effects.motion_blur_ranges(pieces, 1.0, 1.25) == [(1.0, 1.6)]


def test_camera_filter_disabled_returns_none():
    assert effects.camera_filter([], 3.0, 1920, 1080, 30, {"enabled": False}, {"enabled": False}, True) is None
    f = effects.camera_filter([{"t": 1.0, "anchor": True, "streak": 3}], 3.0, 1920, 1080, 30,
                              {"enabled": True, "punch": 1.1, "attack_s": 0.05, "release_s": 0.4, "drift": 1.0},
                              {"enabled": True, "amplitude_px": 10, "decay_s": 0.2, "freq_hz": 12}, True)
    assert f.startswith("perspective=") and "eval=frame" in f


def test_audio_graph_has_one_branch_per_piece():
    pieces = [Piece("normal", 1.0, 2.0, 0.0, 1.0), Piece("slow", 2.0, 2.3, 1.0, 2.0),
              Piece("freeze", 2.3, 2.3, 2.0, 2.3)]
    lines = effects.audio_graph(pieces, 0.5, 2.3, [{"audio_index": 1, "gain_db": 0}], "echo")
    text = "\n".join(lines)
    assert "asplit=3" in text and text.count("[aq") == 6 and "aecho" in text
    assert effects.audio_graph(pieces, 0.5, 2.3, [], "echo")[0].startswith("anullsrc")


def test_temporal_blends_never_use_timeline_enable():
    """tmix with `enable` mixes in empty buffers (green frames); blends must go through overlay."""
    from r6montage.config import load_preset
    from r6montage.timeline import Segment
    pieces = [Piece("normal", 1.0, 2.0, 0.0, 1.0), Piece("ramp", 2.0, 2.6, 1.0, 1.3),
              Piece("slow", 2.6, 2.8, 1.3, 1.8), Piece("normal", 2.8, 3.5, 1.8, 2.5)]
    seg = Segment(index=0, shot={}, video_path="x.mp4", clip_duration=10.0, cut_in=0, cut_out=75,
                  impact_frame=40, pieces=pieces, events=[])
    for pid in ("aggressive_velocity", "cinematic"):
        graph = effects.segment_graph(seg, fps=30, width=1920, height=1080, src_w=1920, src_h=1080, s0=0.5,
                                      preset=load_preset(pid), vertical_mode="crop", final_quality=True,
                                      audio_inputs=[], slowmo_audio="echo")
        assert "tmix" in graph
        for part in graph.split(","):
            assert not (part.lstrip("[]abm").startswith("tmix") and "enable" in part)
        assert "overlay=enable=" in graph
