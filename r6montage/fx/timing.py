"""One clock for every impact effect.

Each effect used to carry its own onset offsets and hard-coded easings, so a combined hit was a
handful of slightly different moments. Here every effect is the same shape - rise, hold, fall -
placed around the kill frame by the same rule:

    onset = kill + shared offset - lead * attack

`lead` is the share of the rise that happens before the kill frame: 0.5 centres the rise on it,
1 puts the peak exactly on it (`peak_on_impact`), a negative value starts after it. The shared
settings (`effects.timing`) move or stretch the whole impact together.

Rises are never shorter than `min_attack` output frames: camera moves that complete within one
frame read as a glitch, not as motion.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import curves


@dataclass(frozen=True)
class Shape:
    attack_s: float
    release_s: float
    attack_ease: str = "sine"
    release: str = "exp"
    lead: float = 0.5
    min_attack: float = 1.0          # output frames
    release_key: str = "release_s"


SHAPES = {
    "zoom": Shape(0.1, 0.45, min_attack=3),
    "shake": Shape(0.1, 0.45, lead=0.0, min_attack=3, release_key="duration_s"),
    "kick": Shape(0.1, 0.18, min_attack=3, release_key="kick_release_s"),
    "rotation": Shape(0.1, 0.6, min_attack=3),
    "flash": Shape(1 / 30, 0.22),
    "bloom": Shape(0.05, 0.35, min_attack=1.5),
    "chromatic": Shape(0.05, 0.2, min_attack=1.5),
    "beat_pulse": Shape(0.06, 0.22, min_attack=2),
}


def envelope(name: str, cfg: dict, t, at: float, *, fps: float, shared: dict | None = None,
             soft: bool = False):
    """0..1 intensity of effect `name` over times `t` for an impact at time `at`.
    soft: the kill time is approximate, so rise over twice the time."""
    d, sh = SHAPES[name], shared or {}
    own = {} if name == "kick" else cfg          # the kick shares the shake's settings block
    attack = own.get("attack_s", d.attack_s) * (2.0 if soft else 1.0) * sh.get("attack_scale", 1.0)
    attack = max(attack, d.min_attack / fps)
    release = cfg.get(d.release_key, d.release_s) * sh.get("release_scale", 1.0)
    lead = 1.0 if own.get("peak_on_impact") else d.lead
    onset = at + sh.get("offset_s", 0.0) - lead * attack
    curve = "sine" if name == "kick" else cfg.get("decay" if name == "shake" else "release", d.release)
    if name == "kick" or curve == "spring":
        hz = cfg.get("spring_hz", 3.0)
        over = cfg.get("overshoot", 0.12)
        if name == "kick":
            over = cfg.get("kick_rebound", 0.25)
            # Settles (to a few percent) within the release time, but never swings faster than the
            # output frame rate can show.
            hz = min(0.75 / max(release, 1e-3), curves.max_frequency_for(fps) * 0.65)
        rise = curves.pulse(t, onset, attack, 1.0, own.get("attack_ease", d.attack_ease), "linear", hold=1e9)
        return rise * curves.spring_release(t, onset + attack, hz, over)
    return curves.pulse(t, onset, attack, release, own.get("attack_ease", d.attack_ease), curve,
                        own.get("hold_s", 0.0))


def freeze_hold(freeze: dict, streak: int, bpm: float | None = None) -> float:
    """Length of the hold for this kill (0 = none). The hold starts on the beat the kill landed on;
    with sync_to_beat it also ends on a sixteenth of the song, so the release is heard as well."""
    if not freeze.get("enabled") or streak < freeze.get("min_streak", 3):
        return 0.0
    f = float(freeze["duration_s"])
    if freeze.get("sync_to_beat") and bpm and f > 0:
        step = 60.0 / bpm / 4
        f = max(round(f / step), 1) * step
    return f
