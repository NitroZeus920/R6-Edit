"""Frame processor: renders one segment with the V2 effects engine.

    FFmpeg (decode source range, CFR raw BGR) -> Python/OpenCV (time map, shutter blur through the
    camera, zoom/shake/rotation, chromatic aberration, exposure flash, bloom, freeze desaturation)
    -> FFmpeg (geometry, colour grade, letterbox, encode)

Memory is bounded: source frames are streamed and only a small window around the current source
position is kept. The same function renders Effect Lab previews and final montages.
"""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .. import effects as legacy  # geometry, grade and letterbox builders are kept from V1
from .. import tools
from . import director as director_mod
from . import timemap as timemap_mod

AUDIO_SR = 48000


def _cv2():
    import cv2
    cv2.setNumThreads(4)
    return cv2


# ----------------------------------------------------------------------------- planning

@dataclass
class SegmentPlan:
    tm: timemap_mod.TimeMap
    director: director_mod.ShotDirector
    frames: int
    fps: int
    src_fps: float
    s0: float                 # decode start (source seconds)
    span: float               # decode length
    freezes: list = field(default_factory=list)
    shutter: float = 0.0      # fraction of a frame interval (180° = 0.5)
    max_samples: int = 1
    slowmo_mode: str = "nearest"
    blur_mode: str = "flow"   # flow: smear along measured pixel motion; frames: average real frames
    fast_duck: bool = False   # Smart Sequence: quieter game audio during sped-up downtime

    def frame_times(self) -> np.ndarray:
        return np.arange(self.frames) / self.fps

    def curves(self) -> dict:
        """Per-frame curves for the Effect Lab graph and for tests."""
        t = self.frame_times()
        cam = self.director.camera(t)
        light = self.director.light(t)
        return {"t": t.round(4).tolist(), "speed": self.tm.speed(t).round(4).tolist(),
                "source_t": self.tm.source_time(t).round(4).tolist(), "zoom": cam.zoom.round(5).tolist(),
                "rotation": cam.rot.round(4).tolist(), "shake_x": cam.tx.round(3).tolist(),
                "shake_y": cam.ty.round(3).tolist(), **{k: v.round(4).tolist() for k, v in light.items()},
                "hits": self.director.summary(), "impact_t": round(self.tm.t_impact, 4)}


def plan_segment(seg, effects: dict, speed: dict, *, fps: int, src_w: int, src_h: int, src_fps: float = 30.0,
                 beats: list[float] | None = None, beat_energy: list[float] | None = None) -> SegmentPlan:
    frames = seg.frames
    t_imp = (seg.impact_frame - seg.start_frame) / fps
    kill_times = seg.shot.get("kill_times") or []
    s_imp = kill_times[-1] if kill_times else seg.pieces[0].src_start
    ramp_on = effects.get("speed_ramp", {}).get("enabled", True) and speed.get("enabled", True)
    sequence = bool(seg.shot.get("sequence"))
    ease_s = speed.get("ease_s", 0.22)
    if sequence:
        # Smart Sequence downtime ramps belong to the editing mode, not to the visual preset:
        # always eased, a little longer than a kill ramp so 1x -> 4x -> 1x reads as one motion.
        ramp_on, ease_s = True, max(ease_s, 0.35)
    tm = timemap_mod.build(seg.pieces, fps=fps, clip_duration=seg.clip_duration, t_impact=t_imp, s_impact=s_imp,
                           ease=speed.get("ease", "sine"), ease_s=ease_s, smooth=ramp_on,
                           src_fps=src_fps)
    # Explicit freezes at the kill (not the holds used to pad missing footage).
    # Padding holds (missing footage) are never styled; only freezes the preset asked for.
    fz = effects.get("freeze", {})
    freezes = [(p.out_start, p.out_end) for p in seg.pieces
               if fz.get("enabled") and p.kind == "freeze" and abs(p.src_start - s_imp) < 1e-3
               and p.out_end - p.out_start > 1e-3 and p.out_start <= t_imp + 1.0 / fps]
    # Kill moments re-derived from the smooth time map, so effects hit the frame the kill is shown on.
    events = []
    metas = {round(e["t"], 3): e for e in seg.events}
    for j, kt in enumerate(kill_times):
        anchor = j == len(kill_times) - 1
        t = t_imp if anchor else tm.output_time_of(kt)
        if t is None:
            continue
        km = (seg.shot.get('kills_meta') or [])
        meta = km[j] if j < len(km) else {}
        src_ev = next((e for e in seg.events if meta.get('kill_id') and e.get('kill_id') == meta['kill_id']), None)
        if src_ev is None:
            src_ev = next((e for e in seg.events if e.get('anchor') == anchor), {})
        src_ev = {**src_ev, **{k:meta[k] for k in ('streak', 'headshot') if k in meta}}
        events.append({**src_ev, "t": float(t), "anchor": anchor})
    if not events:
        events = [dict(e) for e in metas.values()]
    dur = frames / fps
    director = director_mod.ShotDirector(events, effects, duration=dur, fps=fps, src_w=src_w, src_h=src_h,
                                         beats=beats, beat_energy=beat_energy, freezes=freezes)
    t = np.arange(frames) / fps
    src = tm.source_time(np.concatenate([t - 0.5 / fps, t + 0.5 / fps]))
    s0 = max(float(src.min()) - 2.0 / src_fps, 0.0)
    span = float(src.max()) - s0 + 3.0 / src_fps
    mb = effects.get("motion_blur", {})
    shutter = (mb.get("shutter_deg", 180) / 360.0) if mb.get("enabled") else 0.0
    return SegmentPlan(tm=tm, director=director, frames=frames, fps=fps, src_fps=src_fps, s0=s0, span=span,
                       freezes=freezes, shutter=shutter, max_samples=int(mb.get("max_samples", 8)),
                       slowmo_mode=speed.get("slowmo_mode", "nearest"), blur_mode=mb.get("mode", "flow"),
                       fast_duck=sequence)


# ----------------------------------------------------------------------------- source frames

class FrameSource:
    """Streams decoded source frames in order; keeps only a small window in memory."""

    def __init__(self, path: str, s0: float, span: float, src_fps: float, w: int, h: int):
        self.w, self.h, self.fps = w, h, src_fps
        self.size = w * h * 3
        self.proc = subprocess.Popen(
            [tools.ffmpeg(), "-v", "error", "-ss", f"{s0:.4f}", "-t", f"{span:.4f}", "-i", path, "-map", "0:v:0",
             "-vf", f"fps={src_fps}:round=near", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=tools.CREATE_NO_WINDOW)
        self.err: list[bytes] = []
        threading.Thread(target=lambda: self.err.extend(self.proc.stderr), daemon=True).start()
        self.frames: dict[int, np.ndarray] = {}
        self.next_index = 0
        self.ended = False

    def _read_one(self) -> bool:
        buf = bytearray(self.size)
        view = memoryview(buf)
        got = 0
        while got < self.size:
            n = self.proc.stdout.readinto(view[got:])
            if not n:
                break
            got += n
        if got < self.size:
            self.ended = True
            return False
        self.frames[self.next_index] = np.frombuffer(buf, np.uint8).reshape(self.h, self.w, 3)
        self.next_index += 1
        return True

    def get(self, i: int) -> np.ndarray:
        i = max(i, 0)
        while i >= self.next_index and not self.ended:
            self._read_one()
        if i >= self.next_index:          # past the decoded range: hold the last real frame
            i = self.next_index - 1
        if i not in self.frames:
            i = min(self.frames, key=lambda k: abs(k - i))
        return self.frames[i]

    def release_before(self, i: int):
        for k in [k for k in self.frames if k < i]:
            del self.frames[k]

    def close(self):
        try:
            self.proc.stdout.close()
        except OSError:
            pass
        self.proc.kill()
        self.proc.wait()


# ----------------------------------------------------------------------------- per-frame ops

def _affine(zoom: float, rot_deg: float, tx: float, ty: float, w: int, h: int) -> np.ndarray:
    """Source -> output matrix: out = z·R(θ)·(src - c - T) + c."""
    th = np.radians(rot_deg)
    c, s = np.cos(th) * zoom, np.sin(th) * zoom
    cx, cy = w / 2, h / 2
    a = np.array([[c, -s], [s, c]])
    off = np.array([cx, cy]) - a @ np.array([cx + tx, cy + ty])
    return np.hstack([a, off[:, None]])


def _is_identity(zoom, rot, tx, ty) -> bool:
    return abs(zoom - 1) < 1e-6 and abs(rot) < 1e-6 and abs(tx) < 1e-3 and abs(ty) < 1e-3


def _exposure_lut(stops: float, desat: float = 0.0) -> np.ndarray:
    """Exposure in (approximately) linear light with a soft shoulder: blacks stay black,
    highlights roll off instead of clipping flat."""
    x = np.arange(256) / 255.0
    lin = x ** 2.2 * (2.0 ** stops)
    knee = 0.75
    y = np.where(lin <= knee, lin, knee + (1 - knee) * (1 - np.exp(-(lin - knee) / (1 - knee))))
    return np.clip(np.round(y ** (1 / 2.2) * 255), 0, 255).astype(np.uint8)


class FrameRenderer:
    def __init__(self, plan: SegmentPlan, src_w: int, src_h: int, bloom_threshold: float = 0.72):
        self.p, self.w, self.h = plan, src_w, src_h
        self.cv2 = _cv2()
        self.bloom_thr = int(bloom_threshold * 255)
        t = plan.frame_times()
        self.cam = plan.director.camera(t)
        self.light = plan.director.light(t)
        self.speed = plan.tm.speed(t)
        self._luts: dict[float, np.ndarray] = {}
        self._flow_cache = None
        self._dis = None
        self._grid = None
        self.last_span = 0.0

    def samples(self, n: int) -> list[tuple[float, float, tuple]]:
        """(weight, source time, camera) per shutter sub-sample of output frame n."""
        p = self.p
        t = n / p.fps
        if p.shutter <= 0:
            cam = (self.cam.zoom[n], self.cam.rot[n], self.cam.tx[n], self.cam.ty[n])
            return [(1.0, float(p.tm.source_time(t)), cam)]
        half = p.shutter / p.fps / 2
        s_a, s_b = p.tm.source_time([t - half, t + half])
        src_span = (s_b - s_a) * p.src_fps          # source frames crossed during the shutter
        self.last_span = float(src_span)
        z = self.cam.zoom
        # Camera travel during the shutter, in pixels at the frame edge.
        i0, i1 = max(n - 1, 0), min(n + 1, p.frames - 1)
        travel = (abs(self.cam.tx[i1] - self.cam.tx[i0]) + abs(self.cam.ty[i1] - self.cam.ty[i0])
                  + abs(z[i1] - z[i0]) * self.w / 2 + abs(np.radians(self.cam.rot[i1] - self.cam.rot[i0])) * self.w / 2)
        travel *= p.shutter / max(i1 - i0, 1)
        need_src = src_span if p.blur_mode == "frames" else 1.0   # flow mode blurs content separately
        k = int(np.clip(np.ceil(max(need_src, travel / 3.0)), 1, p.max_samples))
        if k == 1:
            cam = (self.cam.zoom[n], self.cam.rot[n], self.cam.tx[n], self.cam.ty[n])
            return [(1.0, float(p.tm.source_time(t)), cam)]
        taus = t + (np.arange(k) + 0.5) / k * 2 * half - half
        src = p.tm.source_time(taus)
        cam = p.director.camera(taus)
        return [(1.0 / k, float(src[j]), (cam.zoom[j], cam.rot[j], cam.tx[j], cam.ty[j])) for j in range(k)]

    def source_frame(self, src: FrameSource, s: float, single: bool, slow: bool = False) -> np.ndarray:
        """Source image at source time s. Frames are only blended (never invented) and only in
        'blend' slow-motion mode; otherwise the real frame covering s is used."""
        x = (s - self.p.s0) * self.p.src_fps
        if single and slow and self.p.slowmo_mode == "blend":
            i = int(np.floor(x))
            frac = x - i
            if 0.12 < frac < 0.88:
                return self.cv2.addWeighted(src.get(i), 1 - frac, src.get(i + 1), frac, 0)
            return src.get(i if frac <= 0.12 else i + 1)
        return src.get(int(np.floor(x + 1e-6)))

    def _flow(self, i: int, f0: np.ndarray, f1: np.ndarray) -> np.ndarray:
        """Dense motion (source pixels per source frame) from frame i to i+1, measured at quarter
        resolution with DIS optical flow and cached for consecutive output frames."""
        if self._flow_cache and self._flow_cache[0] == i:
            return self._flow_cache[1]
        cv2 = self.cv2
        q = (self.w // 4, self.h // 4)
        g0 = cv2.cvtColor(cv2.resize(f0, q, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        g1 = cv2.cvtColor(cv2.resize(f1, q, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        if self._dis is None:
            self._dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_FAST)
        flow = self._dis.calc(g0, g1, None)
        flow = cv2.resize(flow, (self.w, self.h), interpolation=cv2.INTER_LINEAR) * 4.0
        self._flow_cache = (i, flow)
        return flow

    def flow_blurred(self, src: FrameSource, s: float, span: float) -> np.ndarray:
        """Real frame at s, smeared along its own measured motion over `span` source frames (the
        motion the shutter would have seen). Static pixels (HUD, crosshair) stay sharp."""
        cv2 = self.cv2
        x = (s - self.p.s0) * self.p.src_fps
        i = int(np.floor(x + 1e-6))
        f0, f1 = src.get(i), src.get(i + 1)
        flow = self._flow(i, f0, f1)
        mag = float(np.percentile(np.abs(flow[::8, ::8]).max(axis=2), 99)) * span
        taps = int(np.clip(np.ceil(mag / 2.0), 1, self.p.max_samples))
        if taps <= 1:
            return f0
        if self._grid is None:
            gx, gy = np.meshgrid(np.arange(self.w, dtype=np.float32), np.arange(self.h, dtype=np.float32))
            self._grid = (gx, gy)
        gx, gy = self._grid
        acc = np.zeros((self.h, self.w, 3), np.float32)
        for tau in (np.arange(taps) + 0.5) / taps - 0.5:
            k = np.float32(-tau * span)
            img = cv2.remap(f0, gx + flow[..., 0] * k, gy + flow[..., 1] * k, cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_REFLECT101)
            acc = cv2.scaleAdd(img.astype(np.float32), 1.0 / taps, acc)
        return np.clip(acc + 0.5, 0, 255).astype(np.uint8)

    def render(self, src: FrameSource, n: int) -> np.ndarray:
        cv2 = self.cv2
        smp = self.samples(n)
        self.last_samples = len(smp)
        single = len(smp) == 1
        # Group sub-samples with the same camera: average their frames first, then warp once.
        acc = None
        groups: list[tuple[float, list, tuple]] = []
        for wgt, s, cam in smp:
            if groups and np.allclose(groups[-1][2], cam, atol=(2e-4, 0.01, 0.25, 0.25)):
                groups[-1][1].append((wgt, s))
                groups[-1] = (groups[-1][0] + wgt, groups[-1][1], groups[-1][2])
            else:
                groups.append((wgt, [(wgt, s)], cam))
        for gw, members, cam in groups:
            span = getattr(self, "last_span", 0.0)
            if self.p.blur_mode == "flow" and self.p.shutter > 0 and span > 1.15:
                # Each camera group covers gw of the shutter: blur content over that share only,
                # so content motion is integrated exactly once across the whole shutter.
                img = self.flow_blurred(src, float(np.mean([m[1] for m in members])), span * gw)
            elif len(members) == 1:
                img = self.source_frame(src, members[0][1], single, slow=self.speed[n] < 0.95)
            else:
                f = np.zeros((self.h, self.w, 3), np.float32)
                for wgt, s in members:
                    f = cv2.scaleAdd(self.source_frame(src, s, False).astype(np.float32), wgt / gw, f)
                img = f
            zoom, rot, tx, ty = cam
            if not _is_identity(zoom, rot, tx, ty):
                m = _affine(zoom, rot, tx, ty, self.w, self.h)
                img = cv2.warpAffine(img, m, (self.w, self.h),
                                     flags=cv2.INTER_CUBIC if single else cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_REFLECT101)
            if single and len(groups) == 1:
                acc = img
                break
            if acc is None:
                acc = np.zeros((self.h, self.w, 3), np.float32)
            acc = cv2.scaleAdd(img.astype(np.float32) if img.dtype != np.float32 else img, gw, acc)
        out = acc if acc.dtype == np.uint8 else np.clip(acc + 0.5, 0, 255).astype(np.uint8)
        # Release frames the time map will never need again (source time is non-decreasing).
        src.release_before(int((smp[0][1] - self.p.s0) * self.p.src_fps) - 2)
        return self.post(out, n)

    def post(self, img: np.ndarray, n: int) -> np.ndarray:
        cv2 = self.cv2
        ca = float(self.light["chroma"][n])
        if ca > 0.25:
            b, g, r = cv2.split(img)
            k = ca / (self.w / 2)
            for ch, scale in ((0, 1 - k), (2, 1 + k)):
                m = cv2.getRotationMatrix2D((self.w / 2, self.h / 2), 0, scale)
                plane = (b, g, r)[ch]
                warped = cv2.warpAffine(plane, m, (self.w, self.h), flags=cv2.INTER_LINEAR,
                                        borderMode=cv2.BORDER_REFLECT101)
                if ch == 0:
                    b = warped
                else:
                    r = warped
            img = cv2.merge([b, g, r])
        bloom = float(self.light["bloom"][n])
        if bloom > 0.01:
            small = cv2.resize(img, (self.w // 4, self.h // 4), interpolation=cv2.INTER_AREA)
            hi = cv2.subtract(small, (self.bloom_thr,) * 3 + (0,))
            hi = cv2.GaussianBlur(hi, (0, 0), 7)
            hi = cv2.resize(hi, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
            img = cv2.addWeighted(img, 1.0, hi, min(bloom * 1.6, 2.5), 0)
        stops = float(self.light["exposure"][n])
        desat = float(self.light["desat"][n])
        if abs(stops) > 0.01:
            key = round(stops, 3)
            lut = self._luts.get(key)
            if lut is None:
                lut = self._luts[key] = _exposure_lut(key)   # per-renderer cache: no sharing between threads
            img = cv2.LUT(img, lut)
        if desat > 0.01:
            grey = cv2.cvtColor(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
            img = cv2.addWeighted(img, 1 - desat, grey, desat, 0)
        return img


# ----------------------------------------------------------------------------- audio

def _decode_audio(path: str, audio_index: int, start: float, duration: float) -> np.ndarray:
    cmd = [tools.ffmpeg(), "-v", "error", "-ss", f"{max(start, 0):.4f}", "-t", f"{duration:.4f}", "-i", path,
           "-map", f"0:a:{audio_index}", "-ac", "2", "-ar", str(AUDIO_SR), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True, creationflags=tools.CREATE_NO_WINDOW)
    if proc.returncode != 0:
        raise tools.ToolError(proc.stderr.decode(errors="replace")[-400:])
    return np.frombuffer(proc.stdout, dtype=np.float32).reshape(-1, 2)


def _retime_game(plan: SegmentPlan, video_path: str, audio_inputs: list[dict], slowmo_audio: str) -> np.ndarray:
    """Game audio retimed with exactly the same time map as the picture (varispeed: slow motion
    lowers the pitch like tape, which also keeps every gunshot on its frame)."""
    n_out = int(round(plan.frames / plan.fps * AUDIO_SR))
    out = np.zeros((n_out, 2), np.float32)
    if not audio_inputs:
        return out
    a0 = max(plan.s0 - 0.1, 0.0)
    mix = None
    for inp in audio_inputs:
        x = _decode_audio(video_path, inp["audio_index"], a0, plan.span + 0.3) * (10 ** (inp.get("gain_db", 0) / 20))
        mix = x if mix is None else mix[:min(len(mix), len(x))] + x[:min(len(mix), len(x))]
    if mix is None or len(mix) < 2:
        return out
    t = np.arange(n_out) / AUDIO_SR
    src = (plan.tm.source_time(t) - a0) * AUDIO_SR
    speed = plan.tm.speed(t)
    idx = np.arange(len(mix))
    for c in range(2):
        out[:, c] = np.interp(src, idx, mix[:, c], left=0, right=0)
    # Freezes: fade to silence and back (a held sample would be a DC click).
    gate = np.clip((speed - 0.02) / 0.08, 0, 1)
    if getattr(plan, "fast_duck", False):
        # Sped-up downtime: varispeed raises the pitch (2x = one octave). Keep it as texture,
        # -10 dB at 3x and faster, so it never sounds like chipmunks; kills stay at full level.
        gate = gate * np.interp(speed, [1.6, 3.0], [1.0, 0.316])
    from scipy.ndimage import uniform_filter1d
    gate = uniform_filter1d(gate, size=int(0.03 * AUDIO_SR))
    out *= gate[:, None].astype(np.float32)
    # Kill freezes: the shot rings out at 1x from the kill instant while the picture holds,
    # so the gunshot lands exactly on the impact frame instead of being gated to silence.
    held = speed < 0.02
    edges = np.flatnonzero(np.diff(held.astype(np.int8)))
    starts = [0] if held[0] else []
    starts += [int(e) + 1 for e in edges if not held[e]]
    for a in starts:
        if abs(a / AUDIO_SR - plan.tm.t_impact) > 2.0 / plan.fps:
            continue                                  # padding holds stay silent
        b = a + int(np.argmin(held[a:])) if not held[a:].all() else n_out
        a = max(a, int(round(plan.tm.t_impact * AUDIO_SR)))   # ring from the kill instant itself
        n = min(b - a + int(0.12 * AUDIO_SR), n_out - a)
        if n <= 0:
            continue
        s_kill = float(plan.tm.source_time(a / AUDIO_SR))
        pos = (s_kill - a0) * AUDIO_SR + np.arange(n)
        # Hand-off: once the picture moves again, the retimed audio restarts at the kill instant
        # and would replay what the ring already played. That stretch (source s_kill .. s_kill +
        # ring length) is held at -12 dB and rises to full level as new material arrives.
        ring_src = n / AUDIO_SR
        after = slice(b, n_out)
        rel = np.clip((src[after] / AUDIO_SR + a0 - s_kill) / ring_src, 0.0, 1.0)
        out[after] *= (0.25 + 0.75 * rel * rel * (3 - 2 * rel))[:, None].astype(np.float32)
        x = np.linspace(0, 1, n)
        env = ((1 - x) ** 2).astype(np.float32)
        for c in range(2):
            out[a:a + n, c] += np.interp(pos, idx, mix[:, c], left=0, right=0).astype(np.float32) * env
    if slowmo_audio == "duck":
        slow = np.clip((1 - speed) / 0.6, 0, 1)
        out *= (1 - 0.5 * uniform_filter1d(slow, size=int(0.05 * AUDIO_SR)))[:, None].astype(np.float32)
    return out


AUDIO_ROLES = ('game', 'discord', 'mic', 'combined')


def render_audio_buses(plan, video_path, audio_inputs, slowmo_audio, bounds=None, l_cut_s=0.0):
    """Separate stereo buses for one shot. With l_cut_s > 0 every bus is n + l_cut_s long: only
    voice may use the extra room (an L-cut past the cut); game and combined stay silent there."""
    from ..voice import natural_voice
    n = round(plan.frames / plan.fps * AUDIO_SR)
    extra = max(0, round(l_cut_s * AUDIO_SR))
    buses = {role: np.zeros((n+extra,2),np.float32) for role in AUDIO_ROLES}
    game = [i for i in audio_inputs if i.get('role','game') == 'game']
    buses['game'][:n] = _retime_game(plan,video_path,game,slowmo_audio)
    bounds = bounds or (0, n/AUDIO_SR)
    start = max(0.,float(plan.tm.source_time(bounds[0]))-.3)
    end = float(plan.tm.source_time(bounds[1]))+l_cut_s+.3
    reports = {}
    for inp in audio_inputs:
        role = inp.get('role','game')
        if role not in ('mic','discord','combined'):
            continue
        raw = _decode_audio(video_path,inp['audio_index'],start,end-start)
        if role == 'combined':
            # Explicit fallback: preserve the inseparable recording at 1x. It cannot provide
            # isolated voices AND gunshot sync under velocity; the UI warns about this limit.
            a,b = round(bounds[0]*AUDIO_SR),min(n,round(bounds[1]*AUDIO_SR))
            offset = max(0,round((float(plan.tm.source_time(bounds[0]))-start)*AUDIO_SR))
            count = min(b-a,len(raw)-offset)
            if count > 0:
                chunk = raw[offset:offset+count].copy()
                fade = min(round(.02*AUDIO_SR),count//2)
                chunk[:fade] *= np.linspace(0,1,fade)[:,None]
                chunk[-fade:] *= np.linspace(1,0,fade)[:,None]
                buses[role][a:a+count] = chunk
            reports[role] = [{'status':'combined_1x','speed':1.,'warning':'Inseparable audio; velocity gunshot sync unavailable.'}]
        else:
            buses[role], reports[role] = natural_voice(raw,start,plan.tm,n,bounds,overhang_s=l_cut_s)
        buses[role] *= 10**(inp.get('gain_db',0)/20)
    return buses, reports


def render_audio(plan, video_path, audio_inputs, slowmo_audio):
    buses, _ = render_audio_buses(plan,video_path,audio_inputs,slowmo_audio)
    return sum(buses.values())


# ----------------------------------------------------------------------------- segment render

def encoder_cmd(out_file: Path, *, src_w: int, src_h: int, fps: int, out_w: int, out_h: int, vertical_mode: str,
                preset: dict, encoder: str, quality: str, graph_file: Path) -> list[str]:
    fx = preset["effects"]
    lines = legacy.geometry_graph("0:v", "vg", out_w, out_h, vertical_mode)
    post = legacy.grade_filters(preset["grade"], fx["grain"], fx["color_grade"].get("enabled", True))
    lb = legacy.letterbox_filter(out_w, out_h, fx["letterbox"])
    if lb:
        post.append(lb)
    post.append("format=yuv420p")
    lines.append(f"[vg]{','.join(post)}[vout]")
    graph_file.write_text(";\n".join(lines), encoding="utf-8")
    return [tools.ffmpeg(), "-hide_banner", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", f"{src_w}x{src_h}", "-r", str(fps), "-i", "-", "-/filter_complex", str(graph_file),
            "-map", "[vout]", *tools.video_codec_args(encoder, quality), "-r", str(fps), str(out_file)]


def render_segment(seg, plan: SegmentPlan, *, preset: dict, src_w: int, src_h: int, out_w: int, out_h: int,
                   vertical_mode: str, encoder: str, quality: str, audio_inputs: list[dict], video_out: Path,
                   audio_out: Path | None, work: Path, cancel=None, on_frame=None, separate_audio=False) -> dict:
    import soundfile as sf

    t0 = time.time()
    graph = work / (video_out.stem + ".v2.txt")
    enc = subprocess.Popen(encoder_cmd(video_out, src_w=src_w, src_h=src_h, fps=plan.fps, out_w=out_w, out_h=out_h,
                                       vertical_mode=vertical_mode, preset=preset, encoder=encoder, quality=quality,
                                       graph_file=graph),
                           stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=tools.CREATE_NO_WINDOW)
    enc_err: list[bytes] = []
    threading.Thread(target=lambda: enc_err.extend(enc.stderr), daemon=True).start()
    src = FrameSource(seg.video_path, plan.s0, plan.span, plan.src_fps, src_w, src_h)
    renderer = FrameRenderer(plan, src_w, src_h)
    samples_used = 0
    try:
        for n in range(plan.frames):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("cancelled")
            frame = renderer.render(src, n)
            samples_used += renderer.last_samples
            enc.stdin.write(frame.tobytes())
            if on_frame:
                on_frame(n + 1, plan.frames)
        enc.stdin.close()
        if enc.wait() != 0:
            raise tools.ToolError("encoder failed:\n" + b"".join(enc_err[-15:]).decode(errors="replace"))
    except BaseException:
        enc.kill()
        enc.wait()
        raise
    finally:
        src.close()
    if audio_out is not None:
        # Separate buses feed the montage mixer, which decides about L-cuts; a standalone render
        # (Effect Lab) has no next shot, so it gets no overhang and exactly the picture's length.
        buses, reports = render_audio_buses(plan, seg.video_path, audio_inputs,
                    preset['audio'].get('slowmo_audio','varispeed'),
                    bounds=(seg.head/plan.fps,(seg.frames-seg.tail)/plan.fps),
                    l_cut_s=preset['audio'].get('voice_l_cut_s', 0.5) if separate_audio else 0.0)
        audio = np.concatenate([buses[r] for r in AUDIO_ROLES],axis=1) if separate_audio else sum(buses.values())
        sf.write(str(audio_out), audio, AUDIO_SR, subtype="FLOAT")
        if separate_audio:
            import json
            audio_out.with_suffix('.routing.json').write_text(json.dumps({'inputs':audio_inputs,'voices':reports},indent=2),encoding='utf-8')
    secs = time.time() - t0
    return {"frames": plan.frames, "seconds": round(secs, 2), "fps": round(plan.frames / max(secs, 1e-6), 1),
            "avg_samples": round(samples_used / max(plan.frames, 1), 2)}
