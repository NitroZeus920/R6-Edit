"""The effect director: decides which effects fire on which kill, and how strongly, then turns
those decisions into continuous per-frame curves (camera and light).

Intensity of a kill ("hit") comes from its streak, headshot, whether it is the shot's anchor kill,
the music energy at that moment, whether it lands on a drop, and how close the previous hit was
(cooldown). Every effect has an activation threshold, so a lone body-shot kill gets a light touch
while an ace on the drop gets the full coordinated impact.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import curves, timing

STREAK_BASE = {1: 0.35, 2: 0.5, 3: 0.7, 4: 0.85, 5: 1.0}


@dataclass
class Hit:
    t: float              # segment-local output time of the kill frame
    intensity: float      # 0 .. ~1.3
    streak: int
    anchor: bool
    headshot: bool
    drop: bool
    approximate: bool
    seed: int
    accent: float = 1.0
    fired: dict = field(default_factory=dict)   # effect -> scaled amount actually used


def hit_intensity(ev: dict, cfg: dict) -> float:
    d = cfg.get("director", {})
    base = STREAK_BASE.get(min(int(ev.get("streak", 1)), 5), 0.35)
    if ev.get("headshot"):
        base += d.get("headshot_bonus", 0.08)
    if not ev.get("anchor", True):
        base *= d.get("non_anchor_scale", 0.6)
    energy = ev.get("energy")
    if energy is not None:
        w = d.get("energy_weight", 0.5)
        base *= (1 - w / 2) + w * float(energy)
    if ev.get("drop"):
        base += d.get("drop_bonus", 0.25)
    return float(np.clip(base * d.get("intensity", 1.0) * ev.get('effect_scale', 1.), 0.0, 1.4))


def plan_hits(events: list[dict], cfg: dict) -> list[Hit]:
    d = cfg.get("director", {})
    cooldown = d.get("cooldown_s", 0.35)
    hits: list[Hit] = []
    last_t = -1e9
    for i, ev in enumerate(sorted(events, key=lambda e: e["t"])):
        inten = hit_intensity(ev, cfg)
        if ev["t"] - last_t < cooldown:
            inten *= d.get("cooldown_scale", 0.5)   # rapid follow-up kills: lighter, not stacked
        hits.append(Hit(t=float(ev["t"]), intensity=inten, streak=int(ev.get("streak", 1)),
                        anchor=bool(ev.get("anchor", True)), headshot=bool(ev.get("headshot")),
                        drop=bool(ev.get("drop")), approximate=bool(ev.get("approximate")),
                        seed=ev.get('seed', 1000 + 17 * i + int(ev["t"] * 1000) % 997),
                        accent=float(ev.get('accent', 1.))))
        last_t = ev["t"]
    return hits


def _active(effect: dict, hit: Hit) -> float:
    """Scaled amount (0 = does not fire) for one effect on one hit."""
    if not effect.get("enabled"):
        return 0.0
    if hit.intensity < effect.get("min_intensity", 0.0):
        return 0.0
    if hit.streak < effect.get("min_streak", 1):
        return 0.0
    if effect.get("anchor_only") and not hit.anchor:
        return 0.0
    if effect.get('drop_only') and not hit.drop:
        return 0.0
    if hit.accent < effect.get('min_accent', 0.):
        return 0.0
    scale = effect.get("intensity_scaling", 1.0)  # 0: fixed amount, 1: proportional to intensity
    return (1 - scale) + scale * hit.intensity


@dataclass
class Camera:
    zoom: np.ndarray
    rot: np.ndarray      # degrees
    tx: np.ndarray       # source pixels
    ty: np.ndarray


WOBBLE_SIZE = (1.0, 0.75)     # shake is wider than it is tall
WOBBLE_RATE = (1.0, 1.13)
WOBBLE_MIN = 0.35              # least share of its size each axis must reach
WOBBLE_SMOOTH = 1.0            # weight of smoothness against dying away


class ShotDirector:
    """Curves for one segment. All times are segment-local output seconds."""

    def __init__(self, events: list[dict], effects: dict, *, duration: float, fps: int, src_w: int, src_h: int,
                 beats: list[float] | None = None, beat_energy: list[float] | None = None,
                 freezes: list[tuple[float, float]] | None = None,
                 cuts: list[tuple[float, str, str, float]] | None = None):
        self.fx, self.duration, self.fps = effects, duration, fps
        self.src_w, self.src_h = src_w, src_h
        self.hits = plan_hits(events, effects)
        self.beats = beats or []
        self.beat_energy = beat_energy or [0.0] * len(self.beats)
        self.freezes = freezes or []
        self.cuts = cuts or []
        d = effects.get('director', {})
        accent_names = {'rotation', 'flash', 'bloom', 'chromatic'}
        last_accent = -1e9
        for h in self.hits:
            for name in ("zoom", "shake", "rotation", "flash", "bloom", "chromatic"):
                amt = _active(effects.get(name, {}), h)
                if amt:
                    h.fired[name] = round(amt, 3)
            if 'max_accents' in d:
                # Choose a coordinated motif, not a pile of every enabled effect. A drop may
                # bypass the accent cooldown; it still respects the preset's visual budget.
                candidates = [name for name in h.fired if name in accent_names]
                patterns = d.get('accent_patterns') or [candidates]
                pattern = patterns[h.seed % len(patterns)]
                eligible = [name for name in pattern if name in candidates][:int(d['max_accents'])]
                if not eligible and candidates and d['max_accents'] > 0:
                    # Advanced Lab edits may enable an accent absent from the stock motif.
                    # Honor that switch while retaining the same visual budget.
                    eligible = candidates[:int(d['max_accents'])]
                if h.t - last_accent < d.get('accent_cooldown_s', .9) and not h.drop:
                    eligible = []
                for name in candidates:
                    if name not in eligible:
                        del h.fired[name]
                if eligible:
                    last_accent = h.t
        self._zoom_margin_cache: tuple | None = None
        self._wobbles: dict[int, list[tuple[int, float]]] = {}

    # ------------------------------------------------------------------ camera
    def _env(self, name: str, t, hit: Hit):
        return timing.envelope(name, self.fx.get("shake" if name == "kick" else name, {}), t, hit.t, fps=self.fps,
                               shared=self.fx.get("timing"), soft=hit.approximate)

    def _wobble(self, h: Hit, cfg: dict, f: float) -> list[tuple[int, float]]:
        """(noise seed, sign) for the x and y wobble of one kill.

        Random noise is as likely to peak 150 ms after the kill as on it, which reads as a second, late
        hit. Of a few seeded candidates this takes the smoothest pair whose shake is clearly strongest
        on the kill (what follows stays under about half of it, but does not have to vanish).
        """
        if id(h) not in self._wobbles:
            t = h.t + np.arange(-8, int(3.2 * self.fps)) / (4 * self.fps)      # quarter frames
            early = t <= h.t + 2.6 / self.fps
            env, kick = self._env("shake", t, h), cfg.get("kick_px", 0.0) * self._env("kick", t, h)
            picks = [(h.seed + 101 * j, side) for j in range(12) for side in (1.0, -1.0)]
            axes, faint = [], []
            for n, towards in enumerate(self._direction(cfg, h)):
                noise = np.stack([side * env * curves.smooth_noise(t, seed + n, f * WOBBLE_RATE[n],
                                                                   max_hz=curves.max_frequency_for(self.fps) * 0.65)
                                  for seed, side in picks])
                axes.append(kick * towards + WOBBLE_SIZE[n] * cfg.get("amplitude_px", 12) * noise)
                # A still axis would count as smooth; both have to take part in the shake.
                faint.append(np.maximum(WOBBLE_MIN - np.abs(noise).max(axis=-1), 0))
            size = np.hypot(axes[0][:, None], axes[1][None])
            peak = np.maximum(size[..., early].max(axis=-1), 1e-6)
            later = size[..., ~early].max(axis=-1) / peak
            jerk = [np.abs(a[:, 8:] - 2 * a[:, 4:-4] + a[:, :-8]).max(axis=-1) for a in axes]   # per frame
            score = (np.maximum(later, 0.5) + WOBBLE_SMOOTH * np.hypot(jerk[0][:, None], jerk[1][None]) / peak
                     + 3 * (faint[0][:, None] + faint[1][None]) + 2 * np.maximum(later - 0.85, 0))
            i, j = np.unravel_index(int(score.argmin()), score.shape)
            self._wobbles[id(h)] = [picks[i], (picks[j][0] + 1, picks[j][1])]
        return self._wobbles[id(h)]

    def raw_camera(self, t) -> Camera:
        t = np.asarray(t, dtype=np.float64)
        zoom = np.ones_like(t)
        rot = np.zeros_like(t)
        tx = np.zeros_like(t)
        ty = np.zeros_like(t)
        z_cfg, s_cfg, r_cfg = self.fx.get("zoom", {}), self.fx.get("shake", {}), self.fx.get("rotation", {})
        max_f = curves.max_frequency_for(self.fps)
        for h in self.hits:
            if "zoom" in h.fired:
                zoom *= 1 + z_cfg.get("amount", 0.1) * h.fired["zoom"] * self._env("zoom", t, h)
            if "shake" in h.fired:
                amt = h.fired["shake"] * self.src_w / 1920
                f = min(s_cfg.get("freq_hz", 4.5), max_f * 0.8)
                # The kick carries the impact: one push along a direction that springs back. The noise
                # rides on it and is what remains while the hit dies away.
                dx, dy = self._direction(s_cfg, h)
                kick = s_cfg.get("kick_px", 0.0) * amt
                if kick:
                    k_env = self._env("kick", t, h)
                    tx += kick * dx * k_env
                    ty += kick * dy * k_env
                env = self._env("shake", t, h)
                ampx = s_cfg.get("amplitude_px", 12) * amt
                # Same choice for every frame of the shot: see _wobble.
                for axis, size, (seed, side), rate in zip((tx, ty), WOBBLE_SIZE, self._wobble(h, s_cfg, f), WOBBLE_RATE):
                    axis += side * size * ampx * env * curves.smooth_noise(t, seed, f * rate, max_hz=max_f * 0.65)
                if s_cfg.get("rotation_deg", 0):
                    rot += s_cfg["rotation_deg"] * h.fired["shake"] * env * curves.smooth_noise(
                        t, h.seed + 2, f * 0.8, max_hz=max_f * 0.65)
            if "rotation" in h.fired:
                amt = r_cfg.get("degrees", 1.0) * h.fired["rotation"] * (1 if h.seed % 2 else -1)
                rot += amt * self._env("rotation", t, h)
        bp = self.fx.get("beat_pulse", {})
        if bp.get("enabled"):
            last_pulse = -1e9
            for b, e in zip(self.beats, self.beat_energy):
                if (e >= bp.get("min_energy", 0.7) and b - last_pulse >= bp.get('min_gap_s', 0.)
                        and not any(abs(b - h.t) < 0.25 for h in self.hits)):
                    zoom *= 1 + bp.get("amount", 0.015) * e * timing.envelope(
                        "beat_pulse", bp, t, b, fps=self.fps, shared=self.fx.get("timing"))
                    last_pulse = b
        if z_cfg.get('enabled') and z_cfg.get('drift', 0):
            # Return to neutral at each cut: a gentle composed move, not permanent overscan.
            zoom *= 1 + z_cfg['drift'] * np.sin(np.clip(t / max(self.duration, .1), 0, 1) * np.pi) ** 2
        fz = self.fx.get("freeze", {})
        for a, b in self.freezes:
            push = fz.get("push_zoom", 0.0)
            if push:
                x = np.clip((t - a) / max(b - a, 1e-3), 0, 1)
                after = curves.pulse(t, b, 1e-3, fz.get("push_release_s", 0.35), "linear", "cubic")
                zoom *= 1 + push * np.where(t < b, curves.ease("cubic", x) * (t >= a), after)
        tr = self.fx.get("transitions", {})
        for at, side, kind, overlap in self.cuts:
            move = self._cut_move(t, at, side, overlap)
            if kind == "zoom":
                # Push through the cut: the old shot accelerates in, the new one settles.
                zoom *= 1 + tr.get("zoom_amount", 0.16) * move * (1.0 if side == "out" else 0.7)
            elif kind == "whip":
                # One pan across the cut: both shots travel the same way.
                tx += tr.get("whip_shift", 0.06) * self.src_w * move * (1 if side == "out" else -1)
        return Camera(zoom=zoom, rot=rot, tx=tx, ty=ty)

    def _cut_move(self, t, at: float, side: str, overlap: float):
        """0 in the body of the shot, 1 at the far end of the overlap; at least 5 frames long."""
        span = max(overlap * 1.5, 5 / self.fps)
        if side == "out":
            return curves.ease("cubic_in", (t - (at + overlap / 2 - span)) / span)
        return 1 - curves.ease("cubic_out", (t - (at - overlap / 2)) / span)

    @staticmethod
    def _direction(cfg: dict, hit: Hit) -> tuple[float, float]:
        """Unit-ish direction of the kick. auto: mostly vertical like recoil, varied per kill."""
        ang = (hit.seed % 360) * math.pi / 180
        side = 1.0 if hit.seed % 2 else -1.0
        return {"vertical": (0.0, 1.0), "horizontal": (side, 0.0),
                "diagonal": (0.7 * side, 0.7)}.get(cfg.get("direction", "auto"),
                                                   (0.4 * math.cos(ang), 0.8 + 0.2 * math.sin(ang)))

    def required_zoom(self, cam: Camera) -> np.ndarray:
        """Smallest zoom that keeps every output corner inside the source image (no borders)."""
        w2, h2 = self.src_w / 2, self.src_h / 2
        th = np.radians(cam.rot)
        c, s = np.cos(th), np.sin(th)
        need = np.ones_like(cam.zoom)
        # Output offset d maps to source offset q = R(-θ)·d / z + T. Inside the source needs
        # |q_x| <= w/2 and |q_y| <= h/2, i.e. z >= |(R(-θ)d)_x| / (w/2 - |T_x|) (same for y).
        room_x = np.maximum(w2 - np.abs(cam.tx), w2 * 0.5)
        room_y = np.maximum(h2 - np.abs(cam.ty), h2 * 0.5)
        for dx, dy in ((-w2, -h2), (w2, -h2), (-w2, h2), (w2, h2)):
            ux, uy = c * dx + s * dy, -s * dx + c * dy
            need = np.maximum(need, np.abs(ux) / room_x)
            need = np.maximum(need, np.abs(uy) / room_y)
        return need

    def camera(self, t) -> Camera:
        """Final camera with border-safe zoom. The protective zoom follows a smoothed upper envelope
        computed over the whole segment (so it breathes smoothly, never pumps frame to frame)."""
        t = np.asarray(t, dtype=np.float64)
        cam = self.raw_camera(t)
        env_t, env_z = self._margin_envelope()
        margin = np.interp(t, env_t, env_z)
        need = self.required_zoom(cam)
        cam.zoom = np.maximum(cam.zoom * margin, np.where(need > 1 + 1e-9, need * 1.0005, 1.0))
        return cam

    def _margin_envelope(self):
        if self._zoom_margin_cache is None:
            step = 1.0 / (self.fps * 4)
            tt = np.arange(-0.5, self.duration + 0.5, step)
            cam = self.raw_camera(tt)
            ratio = np.maximum(self.required_zoom(cam) / np.maximum(cam.zoom, 1e-6), 1.0)
            # Upper envelope (running max over ±0.2 s), then smooth: monotone-safe and jitter-free.
            from scipy.ndimage import gaussian_filter1d, maximum_filter1d
            win = max(int(0.4 / step), 1)
            env = maximum_filter1d(ratio, size=win)
            env = gaussian_filter1d(env, sigma=0.08 / step)
            self._zoom_margin_cache = (tt, np.maximum(env, 1.0))
        return self._zoom_margin_cache

    # ------------------------------------------------------------------ light
    def light(self, t) -> dict[str, np.ndarray]:
        t = np.asarray(t, dtype=np.float64)
        exposure = np.zeros_like(t)   # stops
        bloom = np.zeros_like(t)
        chroma = np.zeros_like(t)     # pixels of R/B separation at the frame edge
        desat = np.zeros_like(t)
        f_cfg, b_cfg, c_cfg = self.fx.get("flash", {}), self.fx.get("bloom", {}), self.fx.get("chromatic", {})
        pulses = []
        for h in self.hits:
            if "flash" in h.fired:
                pulses.append(f_cfg.get("stops", 1.0) * h.fired["flash"] * self._env("flash", t, h))
            if "bloom" in h.fired:
                bloom += b_cfg.get("strength", 0.6) * h.fired["bloom"] * self._env("bloom", t, h)
            if "chromatic" in h.fired:
                chroma += c_cfg.get("amount_px", 5) * h.fired["chromatic"] * self._env("chromatic", t, h)
        fz = self.fx.get("freeze", {})
        for a, b in self.freezes:
            ins = curves.pulse(t, a, 0.06, max(b - a, 0.05) + fz.get("desat_release_s", 0.25), "sine", "sine")
            desat = np.maximum(desat, fz.get("desaturate", 0.0) * ins)
            if fz.get("flash_stops"):
                pulses.append(fz["flash_stops"] * curves.pulse(t, a, 1 / 30, 0.2, "sine", "exp"))
        tr = self.fx.get("transitions", {})
        for at, _, kind, overlap in self.cuts:
            if kind == "flash":       # the same pulse in both shots, so the light carries over the cut
                rise = max(overlap / 2, 2 / self.fps)
                pulses.append(tr.get("flash_stops", 1.3) * curves.pulse(t, at - rise, rise, 0.22, "sine", "exp"))
        if pulses:
            # Overlapping pulses (kill flash + freeze flash, rapid kills) must not add up to a
            # white-out: the total stays close to the strongest one.
            exposure = np.sum(np.array(pulses) ** 4, axis=0) ** 0.25
        # One light budget: while the flash is up, the glow steps back.
        bloom *= 1 - 0.5 * np.clip(exposure / 1.5, 0, 1)
        return {"exposure": exposure, "bloom": np.clip(bloom, 0, 2), "chroma": chroma, "desat": np.clip(desat, 0, 1)}

    def summary(self) -> list[dict]:
        return [{"t": round(h.t, 3), "intensity": round(h.intensity, 3), "streak": h.streak, "anchor": h.anchor,
                 "drop": h.drop, "fired": h.fired} for h in self.hits]
