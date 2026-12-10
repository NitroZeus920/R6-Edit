"""Local music analysis: BPM, beats, downbeats, drops and energy. Results are cached per file."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np

from . import tools
from .config import cache_dir, load_settings

ANALYSIS_VERSION = 9
ONSET_LATENCY_S = 0.022
SR = 22050
HOP = 512
AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"}


def decode(path: str | Path, sr: int = SR, channels: int = 1, start: float = 0.0,
           duration: float | None = None) -> np.ndarray:
    cmd = [tools.ffmpeg(), "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.4f}"]
    if duration:
        cmd += ["-t", f"{duration:.4f}"]
    cmd += ["-i", str(path), "-map", "0:a:0", "-ac", str(channels), "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True, creationflags=tools.CREATE_NO_WINDOW)
    if proc.returncode != 0:
        raise tools.ToolError(f"Could not decode {Path(path).name}: {proc.stderr.decode(errors='replace')[-300:]}")
    data = np.frombuffer(proc.stdout, dtype=np.float32)
    return data.reshape(-1, channels) if channels > 1 else data


def _cache_key(path: Path) -> str:
    st = path.stat()
    raw = f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{ANALYSIS_VERSION}"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


def analyze(path: str | Path, settings: dict | None = None, force: bool = False) -> dict:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Music file not found: {path}")
    cache_file = cache_dir(settings or load_settings(), "music") / f"{_cache_key(path)}.json"
    if not force and cache_file.is_file():
        return json.loads(cache_file.read_text(encoding="utf-8"))
    result = analyze_signal(decode(path), SR)
    result["path"] = str(path)
    result["name"] = path.name
    cache_file.write_text(json.dumps(result), encoding="utf-8")
    return result


def _smooth(x: np.ndarray, frames: int) -> np.ndarray:
    if frames <= 1:
        return x
    kernel = np.hanning(frames * 2 + 1)
    kernel /= kernel.sum()
    return np.convolve(np.pad(x, frames, mode="edge"), kernel, mode="valid")


def _normalise(x: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(x, 5), np.percentile(x, 98)
    return np.clip((x - lo) / (hi - lo + 1e-9), 0, 1)


def _regularise_beats(beats: np.ndarray, duration: float) -> tuple[np.ndarray, float]:
    """Fold the tempo into 75-175 BPM and fill dropped beats so the grid covers the whole track."""
    if len(beats) < 4:
        period = 0.5
        return np.arange(0, duration, period), 60 / period
    period = float(np.median(np.diff(beats)))
    while 60 / period < 75:
        beats = np.sort(np.concatenate([beats, beats[:-1] + np.diff(beats) / 2]))
        period /= 2
    while 60 / period > 175:
        beats = beats[::2]
        period *= 2
    filled = [beats[0]]
    for b in beats[1:]:
        gap = b - filled[-1]
        missing = int(round(gap / period)) - 1
        step = gap / (missing + 1)
        for _ in range(missing):
            filled.append(filled[-1] + step)
        filled.append(b)
    beats = np.array(filled)
    period = float(np.median(np.diff(beats)))
    head = np.arange(beats[0] - period, -1e-6, -period)[::-1]
    tail = np.arange(beats[-1] + period, duration - 0.05, period)
    return np.concatenate([head, beats, tail]), 60 / period


def _grid_score(comb: np.ndarray, times: np.ndarray, fps: float) -> float:
    idx = np.round(np.asarray(times) * fps).astype(int)
    idx = idx[(idx >= 0) & (idx < len(comb))]
    return float(comb[idx].mean()) if len(idx) else 0.0


def analyze_signal(y: np.ndarray, sr: int) -> dict:
    import librosa  # imported lazily: it is slow to import

    duration = len(y) / sr
    if duration < .5 or not np.isfinite(y).all():
        raise ValueError('Choose a finite audio track at least half a second long.')
    if float(np.max(np.abs(y))) < 1e-5 or float(np.sqrt(np.mean(y.astype(np.float64) ** 2))) < 1e-6:
        raise ValueError('The selected audio is silent; there are no musical beats to synchronize.')
    onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=HOP, aggregate=np.median)
    _, beat_frames = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr, hop_length=HOP, tightness=120)
    beats = librosa.frames_to_time(beat_frames, sr=sr, hop_length=HOP)
    beats, bpm = _regularise_beats(np.asarray(beats, dtype=float), duration)

    # Low band (kick/808) energy picks the downbeat phase and helps find drops.
    mel = librosa.feature.melspectrogram(y=y, sr=sr, hop_length=HOP, n_mels=64, fmax=8000)
    mel_db = librosa.power_to_db(mel, ref=np.max)
    mel_freqs = librosa.mel_frequencies(n_mels=64, fmax=8000)
    low = mel_db[mel_freqs < 160].mean(axis=0)
    low_onset = np.maximum(np.diff(low, prepend=low[:1]), 0)
    rms = librosa.feature.rms(y=y, frame_length=2048, hop_length=HOP)[0]
    frame_times = librosa.frames_to_time(np.arange(len(rms)), sr=sr, hop_length=HOP)
    fps = sr / HOP
    rms_db = librosa.amplitude_to_db(rms + 1e-6)
    energy = _normalise(_smooth(rms_db, int(fps * 0.5)))

    def at(curve, t):
        return float(np.interp(t, frame_times, curve))

    def window_mean(curve, t0, t1):
        mask = (frame_times >= t0) & (frame_times < t1)
        return float(curve[mask].mean()) if mask.any() else 0.0

    period = 60 / bpm
    onset_norm = onset_env / (onset_env.max() + 1e-9)
    low_norm = low_onset / (low_onset.max() + 1e-9)

    def local_peak(curve, t, radius=0.05):
        mask = (frame_times >= t - radius) & (frame_times <= t + radius)
        if not mask.any():
            return t, 0.0
        i = np.flatnonzero(mask)[np.argmax(curve[mask])]
        return float(frame_times[i]), float(curve[i])

    # One global grid (tempo + phase) fitted to bass-weighted onsets. Montage music is almost
    # always constant-tempo; a global fit cannot slip onto off-beats in sparse intros.
    from scipy.ndimage import maximum_filter1d
    comb = maximum_filter1d(onset_norm + 1.5 * low_norm, size=3)
    tracked_score = _grid_score(comb, beats, fps)
    # Beat intervals are quantised to 23 ms analysis frames, so the median period can be ~2% off:
    # search coarse (±3%) then fine around the best tempo.
    best = (-1.0, period, 0.0)
    for spread, steps, phase_step in ((0.03, 61, 0.008), (0.0012, 25, 0.002)):
        centre = best[1]
        for p in centre * (1 + np.linspace(-spread, spread, steps)):
            for phi in np.arange(0, p, phase_step):
                s = _grid_score(comb, np.arange(phi, duration, p), fps)
                if s > best[0]:
                    best = (s, p, phi)
    if best[0] >= tracked_score:
        period, phi = best[1], best[2]
        bpm = 60 / period
        grid = np.arange(phi, duration - 0.05, period)
        snapped = []
        for t in grid:
            pt, strength = local_peak(onset_norm, t, radius=0.035)
            snapped.append(pt if strength > 0.25 else t)
        beats = np.maximum.accumulate(np.array(snapped))
    # Spectral-flux peaks trail the actual attack by about one hop; measured on synthetic kicks.
    beats = np.maximum(beats - ONSET_LATENCY_S, 0)

    # Downbeats: bars start where the bass hits and the harmony changes.
    chroma = librosa.feature.chroma_stft(y=y, sr=sr, hop_length=HOP)

    def chroma_change(t):
        a = (frame_times >= t - period) & (frame_times < t)
        b = (frame_times >= t) & (frame_times < t + period)
        if not a.any() or not b.any():
            return 0.0
        return float(np.abs(chroma[:, b].mean(axis=1) - chroma[:, a].mean(axis=1)).sum())

    changes = np.array([chroma_change(t) for t in beats])
    changes = changes / (changes.max() + 1e-9)
    phase_scores = []
    for p in range(4):
        idx = range(p, len(beats), 4)
        phase_scores.append(np.mean([local_peak(low_norm, beats[i])[1] + changes[i] for i in idx])
                            if len(idx) else 0)
    phase = int(np.argmax(phase_scores))
    downbeats = beats[phase::4]

    bar = 4 * period
    drops = []
    for t in downbeats:
        if t < 2 * bar or t + 2 * bar > duration:
            continue  # needs two bars of context on each side
        # A drop is a phrase-level jump in loudness and bass: compare up to 4 bars after with up to
        # 4 bars before, in dB. Phrase-long windows average out chord changes within the phrase,
        # and a build-up (snare roll) lifts the level before the drop, not the bass after it.
        # The phrase jump finds the section change; the 1-bar jump pins it to the exact bar.
        def jump(before_s, after_s):
            d_level = window_mean(rms_db, t, t + after_s) - window_mean(rms_db, t - before_s, t)
            d_bass = window_mean(low, t, t + after_s) - window_mean(low, t - before_s, t)
            return 0.4 * d_level + 0.6 * d_bass
        phrase = jump(min(4 * bar, t), min(4 * bar, duration - t))
        drops.append((t, phrase + 0.5 * jump(bar, bar), window_mean(energy, t, t + 2 * bar)))
    picked = []
    for t, score_db, after in sorted(drops, key=lambda d: d[1], reverse=True):
        score = score_db / 10  # 10 dB phrase jump = strength 1.0
        if score < 0.25 or after < 0.5:
            continue
        if all(abs(t - p["time"]) >= 8 * bar for p in picked):
            picked.append({"time": round(float(t), 3), "strength": round(float(score), 3)})
    picked.sort(key=lambda d: d["time"])

    beat_energy = [round(at(energy, t), 3) for t in beats]
    curve_t = np.arange(0, duration, 0.25)
    bass_energy = _normalise(low)
    result = {
        "version": ANALYSIS_VERSION,
        "duration": round(duration, 3),
        "bpm": round(bpm, 2),
        "beats": [round(float(b), 4) for b in beats],
        "downbeats": [round(float(b), 4) for b in downbeats],
        "drops": picked,
        "beat_energy": beat_energy,
        "energy_curve": [round(at(energy, t), 3) for t in curve_t],
        "energy_curve_step": 0.25,
        "bass_curve": [round(at(bass_energy, t), 3) for t in curve_t],
        "beat_strength": [round(min(1., .55 * local_peak(onset_norm, t + ONSET_LATENCY_S)[1]
                                   + .45 * local_peak(low_norm, t + ONSET_LATENCY_S)[1]), 3) for t in beats],
    }
    from scipy.signal import find_peaks
    from . import composition
    result['transients'] = [round(max(float(frame_times[i]) - ONSET_LATENCY_S, 0), 4)
                            for i in find_peaks(onset_norm, height=.35, distance=max(int(fps * .08), 1))[0]]
    result['bass_impacts'] = [round(max(float(frame_times[i]) - ONSET_LATENCY_S, 0), 4)
                              for i in find_peaks(low_norm, height=.3, distance=max(int(fps * .15), 1))[0]]
    rhythmic = float(np.mean(result['beat_strength'])) if len(beats) else 0.
    result['confidence'] = round(float(np.clip(rhythmic * 1.8, 0, 1)), 3)
    result['warnings'] = ([] if result['confidence'] >= .35 else
                          ['Weak rhythmic evidence: beat and section estimates need listening review.'])
    result['sections'] = composition.sections(result)
    return result


def main_drop(analysis: dict) -> float | None:
    if not analysis["drops"]:
        return None
    return max(analysis["drops"], key=lambda d: d["strength"])["time"]


def list_music(settings: dict | None = None) -> list[Path]:
    from .config import resolve_dir
    folder = resolve_dir(settings or load_settings(), "music_dir")
    return sorted(p for p in folder.rglob("*") if p.suffix.lower() in AUDIO_EXTENSIONS)
