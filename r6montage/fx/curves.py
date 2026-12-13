"""Animation curves for the effects engine: easing, envelopes, band-limited noise.

Everything is evaluated on numpy arrays of times (seconds), so a whole shot's curve is
computed at once and every frame gets an exact value (no per-frame expression parsing).
All curves are deterministic: the same inputs always give the same output.
"""

from __future__ import annotations

import numpy as np

# ----------------------------------------------------------------------------- easing
# Each easing maps x in [0, 1] to [0, 1] with e(0) = 0 and e(1) = 1.


def _clip01(x):
    return np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0)


def linear(x):
    return _clip01(x)


def sine_in_out(x):
    x = _clip01(x)
    return 0.5 - 0.5 * np.cos(np.pi * x)


def cubic_in_out(x):
    x = _clip01(x)
    return np.where(x < 0.5, 4 * x ** 3, 1 - (-2 * x + 2) ** 3 / 2)


def quint_in_out(x):
    x = _clip01(x)
    return np.where(x < 0.5, 16 * x ** 5, 1 - (-2 * x + 2) ** 5 / 2)


def expo_in_out(x):
    x = _clip01(x)
    a = np.where(x < 0.5, 2.0 ** (20 * x - 10) / 2, (2 - 2.0 ** (-20 * x + 10)) / 2)
    return np.where(x <= 0, 0.0, np.where(x >= 1, 1.0, a))


def quad_out(x):
    x = _clip01(x)
    return 1 - (1 - x) ** 2


def cubic_out(x):
    x = _clip01(x)
    return 1 - (1 - x) ** 3


def expo_out(x):
    x = _clip01(x)
    return np.where(x >= 1, 1.0, 1 - 2.0 ** (-10 * x))


def back_out(x, overshoot: float = 1.70158):
    x = _clip01(x)
    c3 = overshoot + 1
    return 1 + c3 * (x - 1) ** 3 + overshoot * (x - 1) ** 2


def cubic_in(x):
    return _clip01(x) ** 3


EASINGS = {
    "linear": linear, "sine": sine_in_out, "cubic": cubic_in_out, "quint": quint_in_out, "expo": expo_in_out,
    "quad_out": quad_out, "cubic_out": cubic_out, "expo_out": expo_out, "back_out": back_out, "cubic_in": cubic_in,
}
# In-out easings are point-symmetric (e(x) + e(1 - x) = 1): a speed step eased with them keeps the
# same area, so the kill still lands on the beat after smoothing.
SYMMETRIC = {"linear", "sine", "cubic", "quint", "expo"}


def ease(name: str, x):
    try:
        return EASINGS[name](x)
    except KeyError:
        raise ValueError(f"unknown easing '{name}'; choose one of {sorted(EASINGS)}") from None


# ----------------------------------------------------------------------------- envelopes

def pulse(t, t0: float, attack: float, release: float, attack_ease: str = "cubic_out",
          release_curve: str = "exp", hold: float = 0.0):
    """0 before t0, rises to 1 over `attack`, holds, then decays over `release`.

    release_curve "exp" decays to ~1% at t0+attack+hold+release (natural, like a struck object);
    any easing name instead falls with that easing and reaches exactly 0.
    """
    t = np.asarray(t, dtype=np.float64)
    out = np.zeros_like(t)
    a = max(attack, 1e-4)
    rise = (t >= t0) & (t < t0 + a)
    out[rise] = ease(attack_ease, (t[rise] - t0) / a)
    top = (t >= t0 + a) & (t < t0 + a + hold)
    out[top] = 1.0
    tail = t >= t0 + a + hold
    x = (t[tail] - (t0 + a + hold)) / max(release, 1e-4)
    if release_curve == "exp":
        out[tail] = np.exp(-4.6 * x)  # e^-4.6 = 1%
    else:
        out[tail] = 1.0 - ease(release_curve, x)
    return out


def damped_spring(t, t0: float, freq_hz: float, damping: float):
    """Unit impulse response of a damped spring (starts at 0, kicks to ~1, rings and settles).
    Used for zoom punches with a little overshoot and for camera kick-back."""
    t = np.asarray(t, dtype=np.float64)
    dt = np.maximum(t - t0, 0.0)
    w = 2 * np.pi * freq_hz
    zeta = min(max(damping, 1e-3), 0.999)
    wd = w * np.sqrt(1 - zeta ** 2)
    env = np.exp(-zeta * w * dt) * np.sin(wd * dt)
    # Analytic first peak (independent of which timestamps are evaluated together).
    t_pk = np.arctan(wd / (zeta * w)) / wd
    peak = np.exp(-zeta * w * t_pk) * np.sin(wd * t_pk)
    return np.where(t >= t0, env / peak, 0.0)


def spring_release(t, t0: float, freq_hz: float, overshoot: float):
    """1 until t0, then lets go like a damped spring: leaves its peak without a kink, swings past
    the rest position by `overshoot` (share of the amplitude) once, and settles at 0."""
    t = np.asarray(t, dtype=np.float64)
    dt = np.maximum(t - t0, 0.0)
    ln = np.log(min(max(overshoot, 1e-3), 0.9))
    zeta = -ln / np.sqrt(np.pi ** 2 + ln ** 2)          # overshoot = exp(-pi*zeta/sqrt(1-zeta^2))
    wd = 2 * np.pi * freq_hz
    decay = wd * zeta / np.sqrt(1 - zeta ** 2)
    return np.exp(-decay * dt) * (np.cos(wd * dt) + decay / wd * np.sin(wd * dt))


# ----------------------------------------------------------------------------- noise

def smooth_noise(t, seed: int, freq_hz: float, octaves: int = 2, max_hz: float | None = None):
    """Band-limited 1-D noise in [-1, 1]: a sum of a few sines with seeded random frequencies and
    phases near `freq_hz`. Unlike a single sine it never looks periodic, and keeping `freq_hz` well
    below fps/4 means it is sampled smoothly at 30 fps (no strobing/jitter)."""
    t = np.asarray(t, dtype=np.float64)
    rng = np.random.default_rng(seed)
    total = np.zeros_like(t)
    norm = 0.0
    for o in range(octaves):
        for _ in range(3):
            f = freq_hz * (2 ** o) * rng.uniform(0.7, 1.3)
            amp = 0.5 ** o
            if max_hz is not None and f > max_hz:
                # Fold into the allowed band (never drop: a high setting must still shake).
                f = max_hz * (0.75 + 0.25 * (f / max_hz % 1.0))
            total += amp * np.sin(2 * np.pi * f * t + rng.uniform(0, 2 * np.pi))
            norm += amp
    return total / (max(norm, 1e-9) * 0.6)  # sum of random-phase sines rarely exceeds ~60 % of its bound


def max_frequency_for(fps: float) -> float:
    """Highest motion frequency that still reads as smooth motion: 4 samples per cycle."""
    return fps / 4.0
