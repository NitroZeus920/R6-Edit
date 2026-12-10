"""Local, inspectable musical structure and style decisions (no learned model/API).

Section names describe measured energy, not semantic verse/chorus recognition.
All seeded choices use stable hashes, including across Python processes.
"""
from __future__ import annotations

import hashlib
import math
from statistics import mean


def unit_random(seed: int, key: str) -> float:
    raw = hashlib.sha256(f'{seed}|{key}'.encode()).digest()
    return int.from_bytes(raw[:8], 'big') / (2**64 - 1)


def value_at(a: dict, t: float, key: str = 'energy_curve') -> float:
    xs = a.get(key) or []
    if not xs:
        return 0.5 if key == 'energy_curve' else 0.0
    step = a.get('energy_curve_step', 0.25)
    pos = min(max(t / step, 0), len(xs) - 1)
    i = int(pos)
    return float(xs[i] + (xs[min(i + 1, len(xs) - 1)] - xs[i]) * (pos - i))


def sections(a: dict) -> list[dict]:
    duration = a['duration']
    bar = 240 / max(a['bpm'], 1)
    # Two-bar windows avoid treating every drum hit as a structural change.
    boundaries = [0.] + [t for t in (a.get('downbeats') or []) if t >= 2 * bar and t < duration - bar]
    accepted = [0.]
    for t in boundaries[1:]:
        if t - accepted[-1] < 2 * bar:
            continue
        before = mean(value_at(a, max(t - bar + j * bar / 8, 0)) for j in range(8))
        after = mean(value_at(a, t + j * bar / 8) for j in range(8))
        if abs(after - before) >= .16 or t - accepted[-1] >= 8 * bar:
            accepted.append(t)
    accepted += [duration]
    out = []
    for lo, hi in zip(accepted, accepted[1:]):
        e = mean(value_at(a, lo + (hi - lo) * j / 12) for j in range(12))
        rise = value_at(a, hi - .25) - value_at(a, lo + .25)
        label = 'build' if rise > .2 else ('drive' if e >= .6 else 'calm')
        if any(lo - .1 <= d['time'] <= lo + bar for d in a.get('drops', [])):
            label = 'drop'
        if hi >= duration - .1 and rise < -.2:
            label = 'release'
        out.append({'start': round(lo, 3), 'end': round(hi, 3), 'kind': label, 'energy': round(e, 3)})
    return out


def section_at(a: dict, t: float) -> str:
    return next((s['kind'] for s in a.get('sections', []) if s['start'] <= t < s['end']), 'drive')


def suggest_windows(a: dict, target: float, profile: dict | None = None, limit: int = 5) -> list[dict]:
    """Rank legal song ranges by energy contrast, musical accents and a usable ending."""
    profile = profile or {}
    length = min(max(target, .5), a['duration'])
    latest = max(a['duration'] - length, 0)
    fraction = profile.get('climax_fraction', .5)
    starts = [0.] + [t for t in a.get('downbeats', []) if 0 <= t <= latest]
    # Always include drop-oriented starts, even on a long track with a thinned candidate grid.
    stride = max(math.ceil(len(starts) / 160), 1)
    candidates = starts[::stride]
    for d in a.get('drops', []):
        desired = max(min(d['time'] - length * fraction, latest), 0)
        candidates.append(min(starts, key=lambda x: abs(x - desired)))
    ranked = []
    for start in sorted(set(candidates)):
        energies = [value_at(a, start + length * j / 40) for j in range(40)]
        lead, peak = mean(energies[:10]), mean(sorted(energies[10:])[-10:])
        drops = [d for d in a.get('drops', []) if start + .15 * length < d['time'] < start + .85 * length]
        drop_score = max((d['strength'] * max(0, 1 - abs((d['time'] - start) / length - fraction)) for d in drops), default=0)
        score = .4 * mean(energies) + .5 * (peak - lead) + .65 * drop_score
        # A fade/silent ending is fine; a mostly silent window is not.
        score -= .6 * sum(e < .04 for e in energies) / len(energies)
        ranked.append({'start': round(start, 4), 'end': round(start + length, 4),
                       'score': round(score, 4), 'reason': 'build to drop' if drops else 'sustained energy'})
    picked = []
    for candidate in sorted(ranked, key=lambda x: (-x['score'], x['start'])):
        if all(abs(candidate['start'] - p['start']) >= max(2, length * .18) for p in picked):
            picked.append(candidate)
        if len(picked) >= limit:
            break
    return picked


def beat_accent(a: dict, t: float) -> float:
    beats = a.get('beats') or []
    if not beats:
        return 0.
    i = min(range(len(beats)), key=lambda j: abs(beats[j] - t))
    if abs(beats[i] - t) > .12:
        return .15
    strengths = a.get('beat_strength') or []
    strength = strengths[i] if i < len(strengths) else value_at(a, t)
    down = any(abs(t - b) < .08 for b in a.get('downbeats', []))
    return min(1., .65 * strength + (.35 if down else .05))
