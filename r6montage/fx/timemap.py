"""Continuous time remapping: output time t (segment-local seconds) -> source time s(t).

The timeline solver (timeline.solve_pieces) decides *how much* footage each part of a shot uses
(constant-speed pieces whose boundaries hit the beat). This module turns those speed steps into a
smooth speed curve, so a velocity ramp accelerates and decelerates instead of jumping:

1. speed steps are eased over a window centred on each boundary (point-symmetric easing keeps the
   area of every step, i.e. the same amount of footage is consumed);
2. the integral is then constrained *directly*: a smooth bump is added to the speed in the early
   normal-speed region so that s(t_impact) equals the kill time exactly (no kink at the impact,
   unlike a rescale);
3. s(t) is non-decreasing and clamped to the clip, freezes are explicit zero-speed holds.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import curves

OVERSAMPLE = 32  # integration steps per output frame


@dataclass
class TimeMap:
    t: np.ndarray        # fine output-time grid (s)
    s: np.ndarray        # source time at each grid point (s, seconds into the clip)
    v: np.ndarray        # speed (source seconds per output second)
    t_impact: float
    s_impact: float
    duration: float
    pin_error: float = 0.0

    def source_time(self, t) -> np.ndarray:
        return np.interp(np.asarray(t, dtype=np.float64), self.t, self.s)

    def speed(self, t) -> np.ndarray:
        return np.interp(np.asarray(t, dtype=np.float64), self.t, self.v)

    def output_time_of(self, src_t: float) -> float | None:
        """First output time showing source time src_t (None if never shown)."""
        if src_t < self.s[0] - 1e-9:
            return None
        idx = np.searchsorted(self.s, src_t - 1e-9)
        if idx >= len(self.s):
            return None
        return float(self.t[idx])


def _steps(pieces) -> list[tuple[float, float, float]]:
    """(out_start, out_end, speed) per piece; freezes have speed 0."""
    return [(p.out_start, p.out_end, 0.0 if p.kind == "freeze" else p.speed) for p in pieces
            if p.out_end - p.out_start > 1e-9]


def build(pieces, *, fps: int, clip_duration: float, t_impact: float, s_impact: float,
          ease: str = "sine", ease_s: float = 0.22, smooth: bool = True, src_fps: float = 30.0,
          accel_s: float | None = None, accel_ease: str | None = None) -> TimeMap:
    """ease/ease_s shape every slow-down; accel_s/accel_ease shape every speed-up (default: the same)."""
    steps = _steps(pieces)
    if not steps:
        raise ValueError("segment has no pieces")
    duration = steps[-1][1]
    n = max(int(round(duration * fps * OVERSAMPLE)), 2) + 1
    t = np.linspace(0.0, duration, n)
    dt = t[1] - t[0]

    # 1. Eased speed steps.
    v = np.full(n, steps[0][2])
    if not smooth or ease_s <= 0:
        for a, b, sp in steps:
            v[(t >= a) & (t < b)] = sp
        v[-1] = steps[-1][2]
    else:
        accel_s = ease_s if accel_s is None else accel_s
        # Asymmetric easings would change how much footage a ramp consumes.
        ease = ease if ease in curves.SYMMETRIC else "sine"
        accel_ease = accel_ease if accel_ease in curves.SYMMETRIC else ease
        for i in range(1, len(steps)):
            (a0, b0, v0), (a1, b1, v1) = steps[i - 1], steps[i]
            if abs(v1 - v0) < 1e-9:
                continue
            width, shape = (accel_s, accel_ease) if v1 > v0 else (ease_s, ease)
            w = min(width, 0.45 * (b0 - a0), 0.45 * (b1 - a1))
            if w < dt * 2:
                v += (v1 - v0) * (t >= a1)
                continue
            # Into a hold: finish decelerating at the boundary, so the held frame is the kill frame
            # itself. Out of a hold: start moving at the boundary. Otherwise centre the window.
            if v1 == 0.0:
                start = a1 - w
            elif v0 == 0.0:
                start = a1
            else:
                start = a1 - w / 2
            v += (v1 - v0) * curves.ease(shape, (t - start) / w)

    # Source start: where the first piece begins.
    s_start = pieces[0].src_start if pieces else 0.0

    def integrate(speed):
        s = np.concatenate([[0.0], np.cumsum((speed[1:] + speed[:-1]) * 0.5 * dt)])
        return s_start + s

    # 2. Constrain the integral: hit the kill exactly at t_impact.
    s = integrate(v)
    i_imp = int(round(t_impact / dt))
    i_imp = min(max(i_imp, 0), n - 1)
    err = s_impact - s[i_imp]
    if abs(err) > 1e-6 and i_imp > 2:
        # Correction bump over the part of the lead-in that is not slow-motion: there the eye
        # cannot notice a few percent of speed. Falls back to the whole lead-in.
        lead = t <= t_impact
        fast = lead & (v >= 0.75 * max(v[lead].max(), 1e-6))
        region = fast if fast.sum() > fps * OVERSAMPLE * 0.2 else lead
        idx = np.flatnonzero(region)
        a, b = t[idx[0]], t[idx[-1]]
        bump = np.zeros(n)
        inside = (t >= a) & (t <= b)
        bump[inside] = np.sin(np.pi * (t[inside] - a) / max(b - a, 1e-6)) ** 2
        area = float(np.sum((bump[1:i_imp + 1] + bump[:i_imp]) * 0.5 * dt))
        if area > 1e-9:
            for _ in range(3):  # re-solve if clipping at zero speed changed the area
                v_try = np.maximum(v + err / area * bump, 0.0)
                s_try = integrate(v_try)
                resid = s_impact - s_try[i_imp]
                if abs(resid) < 1e-7:
                    break
                err += resid
            v, s = v_try, s_try
    # Exact pin (removes the last floating-point residue).
    s = s + (s_impact - s[i_imp]) * np.clip(t / max(t_impact, 1e-6), 0, 1) ** 2 if i_imp > 0 else s

    # 3. Non-decreasing and inside the clip: the last usable instant is the start of the last frame.
    s = np.maximum.accumulate(s)
    last = max(clip_duration - 1.0 / max(src_fps, 1.0), 0.0)
    s = np.clip(s, 0.0, last)
    v = np.gradient(s, dt)
    tm = TimeMap(t=t, s=s, v=np.maximum(v, 0.0), t_impact=t_impact, s_impact=float(s[i_imp]), duration=duration)
    # Validate the pin after every constraint: the kill must be on screen at the impact frame.
    tm.pin_error = abs(float(s[i_imp]) - s_impact)
    if tm.pin_error > 0.5 / src_fps:
        raise ValueError(f"kill at {s_impact:.3f}s cannot be shown at the beat (clip ends at {clip_duration:.3f}s)")
    return tm
