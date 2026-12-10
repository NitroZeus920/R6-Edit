"""Deterministic audio mix in NumPy: loudness-balanced music + gameplay, kill boosts,
ducking, loudness normalisation and a true-peak limiter (no clipping)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy.ndimage import minimum_filter1d
from scipy.signal import lfilter, resample_poly

SR = 48000
REFERENCE_LUFS = -16.0


def db(x: float) -> float:
    return 10 ** (x / 20)


# ----------------------------------------------------------------------------- measurement

def lufs(x: np.ndarray, sr: int = SR) -> float:
    """Integrated loudness, ITU-R BS.1770-4 (K-weighting, 400 ms blocks, absolute + relative gate)."""
    if x.ndim == 1:
        x = x[:, None]
    if sr != 48000:
        raise ValueError("lufs() expects 48 kHz")
    b1, a1 = [1.53512485958697, -2.69169618940638, 1.19839281085285], [1.0, -1.69065929318241, 0.73248077421585]
    b2, a2 = [1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621]
    y = lfilter(b2, a2, lfilter(b1, a1, x, axis=0), axis=0)
    block, step = int(0.4 * sr), int(0.1 * sr)
    if len(y) < block:
        return -70.0
    starts = np.arange(0, len(y) - block + 1, step)
    sq = np.cumsum(np.concatenate([np.zeros((1, y.shape[1])), y ** 2]), axis=0)
    ms = (sq[starts + block] - sq[starts]) / block
    z = ms.sum(axis=1)
    loud = -0.691 + 10 * np.log10(z + 1e-12)
    keep = loud > -70
    if not keep.any():
        return -70.0
    rel = -0.691 + 10 * np.log10(z[keep].mean()) - 10
    keep &= loud > rel
    if not keep.any():
        return -70.0
    return float(-0.691 + 10 * np.log10(z[keep].mean()))


def true_peak_db(x: np.ndarray) -> float:
    up = resample_poly(x, 4, 1, axis=0)
    return float(20 * np.log10(np.max(np.abs(up)) + 1e-12))


# ----------------------------------------------------------------------------- dynamics

def limiter(x: np.ndarray, ceiling_db: float, sr: int = SR, lookahead_s: float = 0.005,
            release_s: float = 0.08) -> np.ndarray:
    """Block-based look-ahead peak limiter (1 ms blocks), then a safety clip at the ceiling."""
    ceiling = db(ceiling_db)
    blk = sr // 1000
    n_blocks = -(-len(x) // blk)
    padded = np.zeros((n_blocks * blk, x.shape[1]))
    padded[: len(x)] = x
    peaks = np.abs(padded).reshape(n_blocks, blk, -1).max(axis=(1, 2))
    need = np.minimum(1.0, ceiling / np.maximum(peaks, 1e-9))
    look = max(int(lookahead_s * 1000), 1)
    need = minimum_filter1d(need, size=2 * look + 1)
    rel = np.exp(-1.0 / (release_s * 1000))
    g = np.empty_like(need)
    cur = 1.0
    for i, n in enumerate(need):
        cur = n if n < cur else rel * cur + (1 - rel) * n
        g[i] = cur
    gains = np.interp(np.arange(len(x)), np.arange(n_blocks) * blk + blk / 2, g)
    return np.clip(x * gains[:, None], -ceiling, ceiling)


def envelope(times: list[float], n: int, sr: int = SR, pre: float = 0.08, hold: float = 0.35,
             release: float = 0.45) -> np.ndarray:
    """0..1 envelope rising just before each kill, holding, then releasing."""
    env = np.zeros(n)
    t = np.arange(n) / sr
    for te in times:
        lo, hi = int(max(te - pre, 0) * sr), int(min(te + hold + release * 4, n / sr) * sr)
        if lo >= hi:
            continue
        tt = t[lo:hi] - te
        e = np.where(tt < 0, 1 + tt / pre, np.where(tt < hold, 1.0, np.exp(-(tt - hold) / release)))
        env[lo:hi] = np.maximum(env[lo:hi], np.clip(e, 0, 1))
    return env


def smooth_gain(g: np.ndarray, sr: int = SR, attack_s: float = 0.02, release_s: float = 0.25) -> np.ndarray:
    """Attack/release smoothing of a gain curve (computed on 1 ms blocks for speed)."""
    blk = sr // 1000
    nb = -(-len(g) // blk)
    gb = np.pad(g, (0, nb * blk - len(g)), mode="edge").reshape(nb, blk).min(axis=1)
    a, r = np.exp(-1 / (attack_s * 1000)), np.exp(-1 / (release_s * 1000))
    out = np.empty_like(gb)
    cur = gb[0]
    for i, v in enumerate(gb):
        cur = a * cur + (1 - a) * v if v < cur else r * cur + (1 - r) * v
        out[i] = cur
    return np.interp(np.arange(len(g)), np.arange(nb) * blk + blk / 2, out)


# ----------------------------------------------------------------------------- mix

def place_segments(segments: list[dict], n: int) -> np.ndarray:
    """segments: [{data (m,2), start (samples), fade_in, fade_out (samples)}] summed into one bus."""
    bus = np.zeros((n, 2))
    for s in segments:
        d = np.array(s["data"], dtype=np.float64, copy=True)
        if s["fade_in"] > 0:
            k = min(s["fade_in"], len(d))
            d[:k] *= np.sin(np.linspace(0, np.pi / 2, k))[:, None] ** 2
        if s["fade_out"] > 0:
            k = min(s["fade_out"], len(d))
            d[len(d) - k:] *= np.cos(np.linspace(0, np.pi / 2, k))[:, None] ** 2
        lo = max(s["start"], 0)
        hi = min(lo + len(d), n)
        if hi > lo:
            bus[lo:hi] += d[: hi - lo]
    return bus


def mix(game: np.ndarray, music: np.ndarray, kill_times: list[float], cfg: dict,
        music_fade_out_s: float = 1.2) -> tuple[np.ndarray, dict]:
    n = len(music)
    game = game[:n] if len(game) >= n else np.pad(game, ((0, n - len(game)), (0, 0)))
    stats = {}
    music_l = lufs(music)
    stats["music_lufs_in"] = round(music_l, 2)
    music = music * db(REFERENCE_LUFS - music_l + cfg.get("music_gain_db", 0)) if music_l > -69 else music
    fo = min(int(music_fade_out_s * SR), n)
    music[n - fo:] *= np.linspace(1, 0, fo)[:, None] ** 1.5
    fi = min(int(0.03 * SR), n)
    music[:fi] *= np.linspace(0, 1, fi)[:, None]

    game_l = lufs(game)
    stats["game_lufs_in"] = round(game_l, 2)
    if game_l > -69:
        # Game sits `game_gain_db` relative to the music, then kills are pushed forward.
        game = game * db(REFERENCE_LUFS + cfg.get("game_gain_db", -5) - game_l)
        game *= (1 + (db(cfg.get("kill_boost_db", 5)) - 1) * envelope(kill_times, n))[:, None]
        # Duck the music under kills and loud gunfire so shots stay audible.
        rms = np.sqrt(np.convolve(game.mean(axis=1) ** 2, np.ones(2400) / 2400, mode="same") + 1e-12)
        level = np.clip((20 * np.log10(rms) + 30) / 18, 0, 1)
        duck_amt = np.maximum(envelope(kill_times, n, hold=0.25, release=0.3), 0.5 * level)
        music *= smooth_gain(db(-cfg.get("duck_db", 6)) ** duck_amt)[:, None]
    out = music + game
    target, tp = cfg.get("target_lufs", -14), cfg.get("true_peak_db", -1.0)
    out_l = lufs(out)
    if out_l > -69:
        out *= db(target - out_l)

    # AAC encoding adds up to ~1 dB of inter-sample overshoot on limited material (measured
    # -1.1 dBTP in the mix -> -0.3 dBTP in the MP4), so the mix keeps 0.8 dB of extra headroom.
    mix_tp = tp - 0.8

    def limited(x):
        for _ in range(3):
            x = limiter(x, mix_tp - 0.4)
            peak = true_peak_db(x)
            if peak <= mix_tp:
                break
            x = x * db(mix_tp - peak - 0.1)
        return x

    # Limiting peaky gunfire lowers loudness; push the input harder until the target is met, but
    # never more than 4 dB into the limiter (beyond that, shots lose their punch).
    extra, result = 0.0, limited(out)
    for _ in range(4):
        shortfall = target - lufs(result)
        if out_l <= -69 or abs(shortfall) < 0.3 or extra >= 4.0:
            break
        extra = min(extra + shortfall, 4.0)
        result = limited(out * db(extra))
    stats.update({"lufs": round(lufs(result), 2), "true_peak_db": round(true_peak_db(result), 2),
                  "limiter_drive_db": round(extra, 2)})
    return result.astype(np.float32), stats


def read_wav(path: Path) -> np.ndarray:
    import soundfile as sf
    data, sr = sf.read(str(path), dtype="float64", always_2d=True)
    if sr != SR:
        raise ValueError(f"{path.name}: expected {SR} Hz, got {sr}")
    return data if data.shape[1] == 2 else np.repeat(data[:, :1], 2, axis=1)
