"""Synthesize a royalty-free test track with a known tempo and drop (deterministic).

    python tools/make_test_track.py music/test_track_140bpm.wav --bpm 140 --bars 48 --drop-bar 17

Structure: quiet intro (hats + pad), a snare-roll build, then a loud drop (kick, 808, clap).
Used for the test montage and for checking the beat detector against ground truth.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 44100


def env(n, decay):
    return np.exp(-np.arange(n) / (decay * SR))


def kick():
    n = int(0.35 * SR)
    t = np.arange(n) / SR
    freq = 45 + 110 * np.exp(-t * 28)
    return np.sin(2 * np.pi * np.cumsum(freq) / SR) * env(n, 0.12)


def bass(freq):
    n = int(0.42 * SR)
    t = np.arange(n) / SR
    return np.tanh(2.2 * np.sin(2 * np.pi * freq * t)) * env(n, 0.25) * 0.7


def noise_hit(rng, length, decay, highpass):
    n = int(length * SR)
    x = rng.standard_normal(n)
    if highpass:
        x = np.diff(x, prepend=0)
    return x * env(n, decay)


def pad(length, freqs):
    t = np.arange(int(length * SR)) / SR
    x = sum(np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t) for f in freqs)
    return x / len(freqs) * 0.25


def place(buf, sample, at, gain):
    i = int(round(at * SR))
    end = min(len(buf), i + len(sample))
    if i < len(buf):
        buf[i:end] += sample[: end - i] * gain


def build(bpm: float, bars: int, drop_bar: int, seed: int = 7):
    rng = np.random.default_rng(seed)
    beat = 60 / bpm
    total = bars * 4 * beat + 2.0
    out = np.zeros(int(total * SR))
    k, hat, snare = kick(), noise_hit(rng, 0.05, 0.012, True), noise_hit(rng, 0.25, 0.07, False)
    chords = [[110, 130.8, 164.8], [98, 123.5, 146.8], [87.3, 110, 130.8], [82.4, 98, 123.5]]
    build_start = drop_bar - 5
    for bar in range(1, bars + 1):
        t0 = (bar - 1) * 4 * beat
        place(out, pad(4 * beat, chords[(bar - 1) % 4]), t0, 0.8 if bar < drop_bar else 0.5)
        for i in range(8):
            place(out, hat, t0 + i * beat / 2, 0.08 if bar < drop_bar else 0.16)
        if build_start <= bar < drop_bar:
            hits = 4 * 2 ** min(bar - build_start, 2)
            for i in range(hits):
                place(out, snare, t0 + i * 4 * beat / hits, 0.1 + 0.4 * (bar - build_start) / 5)
        if bar >= drop_bar and bar <= bars - 2:
            for i in range(4):
                place(out, k, t0 + i * beat, 0.9 if i else 1.0)
            for i in (1, 3):
                place(out, snare, t0 + i * beat, 0.45)
            root = chords[(bar - 1) % 4][0] / 2
            place(out, bass(root), t0, 0.8)
            place(out, bass(root), t0 + 2.5 * beat, 0.6)
    out /= np.max(np.abs(out)) / 0.89
    stereo = np.stack([out, np.roll(out, 40)], axis=1)
    truth = {"bpm": bpm, "first_beat": 0.0, "drop_time": (drop_bar - 1) * 4 * beat, "bars": bars}
    return stereo, truth


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output", type=Path)
    ap.add_argument("--bpm", type=float, default=140)
    ap.add_argument("--bars", type=int, default=48)
    ap.add_argument("--drop-bar", type=int, default=17)
    args = ap.parse_args()
    audio, truth = build(args.bpm, args.bars, args.drop_bar)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    sf.write(args.output, audio, SR, subtype="PCM_16")
    args.output.with_suffix(".truth.json").write_text(json.dumps(truth, indent=1))
    print(f"wrote {args.output} ({len(audio) / SR:.1f} s), truth: {truth}")


if __name__ == "__main__":
    main()
