"""Beat-synchronised timeline generation (pure Python, deterministic, frame-exact).

Every shot is laid out from cut to cut on the music's beat grid:

    cut c ──── normal ──── ramp ── slow ─▶ IMPACT (on a beat) ─ [freeze] ─ slow ── normal ──── cut e

The impact is the moment Medal registered the anchor kill. Speeds are solved so the
footage between the cuts fits exactly, never reading outside the source clip.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import asdict, dataclass, field

from .fx.timing import freeze_hold
from .selection import Group, Shot

STREAK_BADGES = {2: "DOUBLE", 3: "3K", 4: "4K", 5: "ACE"}
# How two shots are joined. The character of flash, zoom and whip comes from the effects engine, which
# moves and lights both shots through the cut (fx/director.py); FFmpeg only cross-fades them. Its own
# fadewhite / zoomin / dissolve burn out, tear the picture up or add noise for a frame.
XFADE_TYPES = {
    "cut": "fade", "flash": "fade", "zoom": "fade", "whip": "fade",
    "dissolve": "fade", "dip": "fadeblack", "blur": "hblur",
}


@dataclass
class Piece:
    kind: str          # normal | ramp | slow | freeze
    src_start: float   # seconds into the source clip
    src_end: float
    out_start: float   # seconds from the segment's first frame (handles included)
    out_end: float

    @property
    def speed(self) -> float:
        out = self.out_end - self.out_start
        return 0.0 if self.kind == "freeze" or out <= 0 else (self.src_end - self.src_start) / out


@dataclass
class Segment:
    index: int
    shot: dict
    video_path: str
    clip_duration: float
    cut_in: int                 # global frame of the cut into this shot
    cut_out: int                # global frame of the cut out of it
    impact_frame: int           # global frame where the anchor kill lands
    head: int = 0               # extra frames before cut_in (transition overlap)
    tail: int = 0               # extra frames after cut_out
    pieces: list[Piece] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)   # kills, segment-local seconds
    transition_in: dict = field(default_factory=lambda: {"type": "cut", "xfade": "fade", "frames": 0})
    transition_out: dict = field(default_factory=lambda: {"type": "cut", "frames": 0})
    beats: list = field(default_factory=list)          # [(segment-local t, music energy)]

    @property
    def start_frame(self) -> int:
        return self.cut_in - self.head

    @property
    def frames(self) -> int:
        return self.cut_out - self.cut_in + self.head + self.tail


@dataclass
class Timeline:
    fps: int
    width: int
    height: int
    duration_frames: int
    music: dict
    segments: list[Segment]
    badges: list[dict]
    beats: list[float]
    drops: list[float]
    warnings: list[str] = field(default_factory=list)
    structure: dict = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return self.duration_frames / self.fps

    def kill_ids(self) -> list[str]:
        return [k for s in self.segments for k in s.shot["kill_ids"]]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["duration"] = self.duration
        return d


# ----------------------------------------------------------------------------- helpers

def _energy_at(analysis: dict, t: float) -> float:
    curve, step = analysis["energy_curve"], analysis["energy_curve_step"]
    i = min(max(int(t / step), 0), len(curve) - 1)
    return curve[i]


def _stable_pick(options: list[str], key: str) -> str:
    h = int(hashlib.sha1(key.encode()).hexdigest()[:8], 16)
    return options[h % len(options)]


def music_window(analysis: dict, target_s: float, lead_s: float, start: float | None = None,
                 profile: dict | None = None) -> tuple[float, float]:
    """Pick [start, end) of the song so the main drop arrives after a short lead-in."""
    from .music import main_drop

    dur = analysis["duration"]
    target = min(target_s, dur - 0.25)
    if target <= 0 or dur < .5:
        raise ValueError('The music window is too short.')
    if start is not None and (not math.isfinite(start) or start < 0 or start >= dur - .5):
        raise ValueError('Music start must fall inside the song, leaving at least half a second.')
    if start is None and profile:
        from .composition import suggest_windows
        start = suggest_windows(analysis, target, profile, limit=1)[0]['start']
    downbeats = analysis["downbeats"] or analysis["beats"] or [0.0]
    if start is None:
        drop = main_drop(analysis)
        if drop is not None:
            lead = min(lead_s, target * 0.5, drop)
            start = max([d for d in downbeats if d <= drop - lead + 1e-6] or [0.0])
        else:
            start = downbeats[0] if downbeats[0] < 2.0 else 0.0
        if start + target > dur:
            start = max([d for d in downbeats if d <= dur - target] or [0.0])
    end = start + target
    beats = analysis["beats"]
    near = [b for b in downbeats if abs(b - end) <= 2 * 60 / analysis["bpm"] and b <= dur]
    near = near or [b for b in beats if abs(b - end) <= 60 / analysis["bpm"] and b <= dur]
    if near:
        end = min(near, key=lambda b: abs(b - end))
    return start, min(end, dur)


# ----------------------------------------------------------------------------- layout

NATURAL = {"pre": 1.0, "ru": 1.0, "R": 0.0, "ss": 1.0, "sp": 0.0, "so": 0.0, "post": 1.0, "f": 0.0}


class _Layout:
    def __init__(self, analysis: dict, preset: dict, fps: int, start: float, end: float, beat_sync: bool,
                 seq: dict | None = None):
        self.a, self.p, self.fps = analysis, preset, fps
        self.start = start
        self.beat_sync = beat_sync
        self.seq = seq                       # Smart Sequence settings (None in Dynamic Montage)
        self._window(end)
        self.reserved_drop: float | None = None

    def _window(self, end: float) -> None:
        start, analysis = self.start, self.a
        self.D = end - start
        rel = lambda xs: [x - start for x in xs if start - 1e-6 <= x <= end + 1e-6]
        self.beats = rel(analysis["beats"])
        self.downbeats = rel(analysis["downbeats"])
        self.drops = [d["time"] - start for d in analysis["drops"] if start + 0.5 < d["time"] < end - 0.5]

    def extend(self, extra_s: float) -> float:
        """Make the music window longer (when the song has music left). Returns the seconds added."""
        end = min(self.start + self.D + extra_s, self.a["duration"] - 0.25)
        added = end - (self.start + self.D)
        if added > 0.05:
            self._window(end)
            return added
        return 0.0

    def frame(self, t: float) -> int:
        return int(round(t * self.fps))

    def cut_grid(self, t: float) -> list[float]:
        if not self.beat_sync:
            return []
        hi = _energy_at(self.a, self.start + t) >= 0.55
        mode = self.p["pacing"]["cut_on_high_energy" if hi else "cut_on_low_energy"]
        if mode == "downbeat":
            return self.downbeats
        if mode == "half":
            mids = [(a + b) / 2 for a, b in zip(self.beats, self.beats[1:])]
            return sorted(self.beats + mids)
        return self.beats

    def speed_cfg(self, streak: int, t: float | None = None) -> dict:
        s = self.p["speed"]
        fx = self.p["effects"]
        enabled = s.get("enabled", True) and fx["speed_ramp"].get("enabled", True)
        f = freeze_hold(fx["freeze"], streak, self.a.get("bpm"))
        if not enabled:
            return {"pre": 1.0, "ru": 1.0, "R": 0.0, "ss": 1.0, "sp": 0.0, "so": 0.0, "post": 1.0, "f": f}
        cfg = {"pre": s["pre_speed"], "ru": s["ramp_up_speed"], "R": s["ramp_up_s"], "ss": s["slow_speed"],
               "sp": s["slow_pre_s"], "so": s["slow_post_s"], "post": s["post_speed"], "f": f}
        if self.p.get('composition') and t is not None:
            e = _energy_at(self.a, self.start + t)
            # Keep deep slow motion brief in a busy passage; quieter music gets more breathing room.
            length = .7 + .45 * (1 - e)
            cfg['sp'] *= length
            cfg['so'] *= length
            cfg['ru'] = 1 + (cfg['ru'] - 1) * (.65 + .35 * e)
        return cfg

    def desired(self, shot: Shot, t: float | None = None) -> tuple[float, float, dict]:
        if shot.kind == "sequence":
            return self._seq_desired(shot, t)
        pc = self.p["pacing"]
        cfg = self.speed_cfg(shot.streak, t)
        a, first = shot.anchor_time, shot.kill_times[0]
        context = pc['context_pre_s']
        if self.p.get('composition') and t is not None:
            context *= 1.15 - .3 * _energy_at(self.a, self.start + t)
            if t < .1:
                context = min(context, self.p['composition'].get('opening_context_s', 1.1))
        src_pre = (a - first) + context
        src_post = pc["context_post_s"]
        normal_pre = max(src_pre - cfg["sp"] - cfg["R"] * cfg["ru"], 0)
        out_pre = normal_pre / cfg["pre"] + cfg["R"] + cfg["sp"] / cfg["ss"]
        out_post = cfg["so"] / cfg["ss"] + cfg["f"] + max(src_post - cfg["so"], 0) / cfg["post"]
        return out_pre, out_post, cfg

    # ------------------------------------------------------------------ Smart Sequence

    def _seq_cfg(self, shot: Shot, t: float | None = None) -> tuple[bool, dict]:
        final = shot.seq.get("part", 0) == shot.seq.get("parts", 1) - 1
        return final, (self.speed_cfg(shot.streak, t) if final else dict(NATURAL))

    def after_kill(self) -> float:
        """Shortest time a shot stays on screen after its kill, so the kill reads before the cut."""
        return float(self.p["pacing"].get("min_after_kill_s", 0.75))

    def _seq_post(self, final: bool, cfg: dict) -> tuple[float, float]:
        """(desired, minimum) output seconds after the part's last kill."""
        if final:
            post = self.p["pacing"]["context_post_s"]
            want = cfg["so"] / cfg["ss"] + cfg["f"] + max(post - cfg["so"], 0) / cfg["post"]
            return want, max(cfg["so"] / cfg["ss"] + cfg["f"] + 0.2, self.after_kill())
        return self.seq["kill_post_s"] + 0.25, max(0.35, self.after_kill() * 0.8)

    def _seq_desired(self, shot: Shot, t: float | None = None) -> tuple[float, float, dict]:
        from .sequence import estimate_part_seconds
        final, cfg = self._seq_cfg(shot, t)
        out_post = self._seq_post(final, cfg)[0]
        est = shot.seq.get("est_s") or estimate_part_seconds(shot, self.p, self.seq)
        return max(est - out_post, 0.5), out_post, cfg

    def place_sequence(self, shot: Shot, c: float, force_impact: float | None = None,
                       must_end: bool = False) -> Segment | None:
        """One part of a sequence: every kill at natural speed and on a beat where the footage allows,
        downtime between kills sped up (eased by the time map), the last kill of the sequence with the
        preset's impact treatment. Earlier parts end on a clean internal cut after their last kill."""
        sq, pc, fps = self.seq, self.p["pacing"], self.fps
        final, cfg = self._seq_cfg(shot, c)
        kt, n = shot.kill_times, len(shot.kill_times)
        pre_w, post_w, vmax, margin = sq["kill_pre_s"], sq["kill_post_s"], sq["max_speed"], 0.02
        beats = [b - c for b in self.beats] if self.beat_sync else []
        q = lambda x: round(x * fps) / fps
        pieces: list[Piece] = []
        T = 0.0
        span0 = (0.0, 0.0)

        def add(kind, s0, s1, out):
            nonlocal T
            if out > 1e-9:
                pieces.append(Piece(kind, s0, s1, T, T + out))
                T += out

        def pick(lo, hi, want, forced=None):
            if forced is not None and lo - 1e-6 <= forced <= hi + 1e-6:
                return q(forced)
            cands = [b for b in beats if lo - 1e-6 <= b <= hi + 1e-6]
            return q(min(cands, key=lambda b: abs(b - want))) if cands else q(min(max(want, lo), hi))

        def approach(avail, anchor):
            """(normal 1x, ramp output R, ramp speed, slow-in source) before a kill, fitted to avail."""
            if not anchor:
                return min(pre_w, avail), 0.0, 1.0, 0.0
            nw, R, ru, sp = max(pre_w * 0.7, 0.35), cfg["R"], cfg["ru"], cfg["sp"]
            over = nw + R * ru + sp - avail
            for _ in range(3):
                if over <= 0:
                    break
                if nw > 0:
                    cut = min(nw, over); nw -= cut; over -= cut
                elif R > 0:
                    cut = min(R * ru, over); R -= cut / ru; over -= cut
                else:
                    sp = max(sp - over, 0.0); over = 0
            return nw, R, ru, sp

        def lay_out(first_at):
            nonlocal T, pieces, span0
            pieces, T = [], 0.0
            times = []
            s_prev, K = None, 0.0
            for j in range(n):
                anchor = final and j == n - 1
                forced = (force_impact - c) if anchor and force_impact is not None else None
                avail = kt[j] - margin if j == 0 else kt[j] - s_prev
                nw, R, ru, sp = approach(avail, anchor)
                ss = cfg["ss"] if anchor else 1.0
                app_src, app_out = nw + R * ru + sp, nw + R + (sp / ss if sp else 0.0)
                if j == 0:
                    # Natural-speed lead-in; its length is flexible so the kill can land on a beat.
                    x_max = max(min(kt[0] - margin - app_src, max(pc["context_pre_s"] * 1.6, 1.0)), 0.0)
                    x_want = min(max(pc["context_pre_s"] - app_src, 0.15), x_max)
                    if self.p.get("composition") and c < 0.1:
                        x_want = min(x_want, self.p["composition"].get("opening_context_s", 1.1))
                    K = pick(min(0.3, x_max) + app_out, x_max + app_out, x_want + app_out, forced) \
                        if first_at is None else q(min(max(first_at, min(0.3, x_max) + app_out), x_max + app_out))
                    if first_at is None:
                        span0 = (min(0.3, x_max) + app_out, x_max + app_out)
                    x = max(K - app_out, 0.0)
                    add("normal", kt[0] - app_src - x, kt[0] - app_src, x)
                else:
                    gap = kt[j] - app_src - s_prev
                    if gap <= 0.25:
                        # Kills close together: natural speed straight through.
                        K = q(T + gap + app_out) if gap > 0 else q(T + app_out)
                        add("normal", s_prev, s_prev + max(gap, 0.0), max(K - app_out - T, 0.0))
                    else:
                        lo, hi = T + gap / vmax + app_out, T + gap + app_out
                        K = pick(lo, hi, lo, forced)
                        add("ramp" if gap / max(K - app_out - T, 1e-6) > 1.05 else "normal",
                            s_prev, s_prev + gap, max(K - app_out - T, 1e-3))
                base = kt[j] - app_src
                add("normal", base, base + nw, nw)
                add("ramp", base + nw, base + nw + R * ru, R)
                add("slow", kt[j] - sp, kt[j], sp / ss if sp else 0.0)
                if pieces:
                    pieces[-1].out_end = K
                T = K
                times.append(K)
                if j < n - 1:
                    pw = min(post_w, kt[j + 1] - kt[j])
                    add("normal", kt[j], kt[j] + pw, pw)
                    s_prev = kt[j] + pw
            return K, times

        K, times = lay_out(None)
        on_beat = lambda x: any(abs(x - b) <= 0.5 / fps + 1e-9 for b in beats)
        if beats and n > 1:
            # Kills that are close together cannot move independently: shift the whole run via the
            # first kill's lead-in so the final kill (and as many others as possible) hit beats.
            def score(ts):
                last_ok = (abs(ts[-1] - (force_impact - c)) <= 0.5 / fps) if final and force_impact is not None \
                    else on_beat(ts[-1])
                return (last_ok, sum(on_beat(x) for x in ts))
            best_k, best = None, score(times)
            f0, f1 = math.ceil(span0[0] * fps - 1e-6), math.floor(span0[1] * fps + 1e-6)
            for f in range(f0, f1 + 1):                 # every frame of the lead-in's range
                b = f / fps
                trial = score(lay_out(b)[1])
                if trial > best:
                    best_k, best = b, trial
            K, times = lay_out(best_k)
        impact = c + K
        out_post, min_post = self._seq_post(final, cfg)
        if impact + min_post > self.D + 1e-6:
            return None
        lo = impact + min_post
        hi = impact + out_post * 1.6 + 0.4
        grid = [g for g in self.cut_grid(impact) if lo - 1e-6 <= g <= self.D + 1e-6]
        if grid:
            within = [g for g in grid if g <= max(hi, lo + 0.01)]
            end = min(within or grid[:1], key=lambda g: abs(g - (impact + out_post)))
        else:
            end = min(max(impact + out_post, lo), self.D)
        for d in self.drops:
            if self.reserved_drop is not None and abs(d - self.reserved_drop) < 1e-6:
                continue
            if lo <= d < end - 1e-6:
                end = d
                break
        if must_end or self.D - end < pc["min_shot_s"]:
            end = self.D
        cf, imf, ef = self.frame(c), self.frame(impact), self.frame(end)
        if not (cf < imf < ef):
            return None
        P = (imf - cf) / fps
        if pieces:
            pieces[-1].out_end = P
        seg = Segment(index=0, shot=shot.describe(), video_path=shot.video_path, clip_duration=shot.clip_duration,
                      cut_in=cf, cut_out=ef, impact_frame=imf)
        seg.pieces = pieces + post_pieces(kt[-1], shot.clip_duration, P, (ef - imf) / fps, cfg)
        return seg

    def place(self, shot: Shot, c: float, force_impact: float | None = None,
              must_end: bool = False) -> Segment | None:
        if shot.kind == "sequence":
            return self.place_sequence(shot, c, force_impact, must_end)
        pc = self.p["pacing"]
        out_pre, out_post, cfg = self.desired(shot, c)
        min_pre = cfg["sp"] / cfg["ss"] + cfg["R"] + 0.15
        cluster_pre = max(shot.anchor_time - shot.kill_times[0] - cfg['sp'] - cfg['R'] * cfg['ru'], 0) / cfg['pre']
        if self.p.get('composition'):
            min_pre = max(min_pre, cluster_pre + cfg['R'] + cfg['sp'] / cfg['ss'] + .08)
        max_pre = out_pre * 1.6 + 0.4
        short_post = cfg["so"] / cfg["ss"] + cfg["f"] + 0.2
        min_post = max(short_post, self.after_kill())
        if c + min_pre + min_post > self.D + 1e-6 and c + min_pre + short_post <= self.D + 1e-6:
            min_post = short_post                       # the song is ending: a shorter hold is fine
        if c + min_pre + min_post > self.D + 1e-6:
            # Little music left: a compact version of the shot (no freeze, half-length slow-mo).
            cfg = dict(cfg, f=0.0, sp=cfg["sp"] / 2, so=cfg["so"] / 2)
            out_pre, out_post = min(out_pre, (self.D - c) * 0.55), min(out_post, (self.D - c) * 0.45)
            min_pre = cfg["sp"] / cfg["ss"] + cfg["R"] + 0.15
            if self.p.get('composition'):
                cluster_pre = max(shot.anchor_time - shot.kill_times[0] - cfg['sp'] - cfg['R'] * cfg['ru'], 0) / cfg['pre']
                min_pre = max(min_pre, cluster_pre + cfg['R'] + cfg['sp'] / cfg['ss'] + .08)
            short_post = cfg["so"] / cfg["ss"] + 0.2
            min_post = max(short_post, self.after_kill() * 0.7)
            if c + min_pre + min_post > self.D + 1e-6:
                min_post = short_post
            if c + min_pre + min_post > self.D + 1e-6:
                return None

        # Impact: the beat closest to where the footage wants it (or the drop, if reachable).
        target = c + out_pre
        # A forced impact (the drop) may take a longer lead-up, as long as the clip has the footage.
        force_max = c + min(out_pre + 4.5, shot.anchor_time / max(cfg["pre"], 0.5) * 0.95 + min_pre)
        if force_impact is not None and c + min_pre <= force_impact <= force_max:
            impact = force_impact
        else:
            cands = [b for b in self.beats if self.beat_sync and c + min_pre <= b <= min(c + max_pre, self.D - min_post)]
            if not cands and self.beat_sync and min_post > short_post:
                # Right at the end of the song: keep the kill on a beat, the hold may be shorter.
                min_post = short_post
                cands = [b for b in self.beats if c + min_pre <= b <= min(c + max_pre, self.D - min_post)]
            if not cands and self.beat_sync and self.D - c < 1.5 * (min_pre + self.after_kill()):
                return None            # no beat left for a kill: the previous shot runs to the end instead
            if self.p.get('composition') and shot.streak >= 3 and cands:
                from .composition import beat_accent
                nearby = [b for b in cands if abs(b - target) <= 60 / self.a['bpm']]
                if nearby:
                    cands = sorted(nearby, key=lambda b: abs(b - target) - .18 * beat_accent(self.a, self.start + b))[:1]
            impact = min(cands, key=lambda b: abs(b - target)) if cands else min(target, self.D - min_post)

        # End cut: a grid point after the post-roll; drops always win as cut points.
        want_end = impact + out_post
        lo = max(impact + min_post, c + pc["min_shot_s"])
        hi = c + pc["max_shot_s"] + (shot.anchor_time - shot.kill_times[0])
        grid = [g for g in self.cut_grid(impact) if lo - 1e-6 <= g <= self.D + 1e-6]
        if grid:
            within = [g for g in grid if g <= max(hi, lo + 0.01)]
            end = min(within or grid[:1], key=lambda g: abs(g - want_end))
        else:
            end = min(max(want_end, lo), self.D)
        for d in self.drops:
            if self.reserved_drop is not None and abs(d - self.reserved_drop) < 1e-6:
                continue  # the main drop is kept for the best play's impact
            if impact + min_post <= d < end - 1e-6:
                end = d
                break
        if must_end or self.D - end < pc["min_shot_s"]:
            end = self.D

        cf, imf, ef = self.frame(c), self.frame(impact), self.frame(end)
        if not (cf < imf < ef):
            return None
        seg = Segment(index=0, shot=shot.describe(), video_path=shot.video_path, clip_duration=shot.clip_duration,
                      cut_in=cf, cut_out=ef, impact_frame=imf)
        seg.pieces = solve_pieces(shot.anchor_time, shot.clip_duration, (imf - cf) / self.fps,
                                  (ef - imf) / self.fps, cfg)
        # A compact final slot may crop the first kill of a cluster. Its accounting must
        # describe what is actually on screen, including usage history and headshot counts.
        keep = [j for j, kt in enumerate(shot.kill_times) if _src_to_out(seg.pieces, kt) is not None]
        if len(keep) != len(shot.kills):
            from dataclasses import replace
            from .selection import score_shot
            shown = replace(shot, kills=[shot.kills[j] for j in keep], kill_times=[shot.kill_times[j] for j in keep])
            if not shown.kills or shown.anchor is not shot.anchor:
                return None
            shown.shot_id = f'{shown.kills[0].kill_id}-{len(shown.kills)}'
            score_shot(shown, self.p['scoring'])
            seg.shot = shown.describe()
            seg.shot['cropped_kill_ids'] = [k.kill_id for j, k in enumerate(shot.kills) if j not in keep]
        return seg


def solve_pieces(a: float, clip_dur: float, P: float, Q: float, cfg: dict) -> list[Piece]:
    """Source/output pieces for one shot body. P = output seconds before impact, Q = after."""
    R, ru, ss, sp, so, f = cfg["R"], cfg["ru"], cfg["ss"], cfg["sp"], cfg["so"], cfg["f"]
    margin = 0.02
    # --- before impact: shrink the ramp, then the slow-in, if the gap to the beat is short.
    normal_out = P - R - sp / ss
    if normal_out < 0:
        R = max(R + normal_out, 0.0)
        normal_out = P - R - sp / ss
    if normal_out < 0:
        sp = max((P - R) * ss, 0.0)
        normal_out = 0.0
    avail = a - sp - R * ru - margin
    if avail < 0:  # kill right at the start of the clip: no ramp, slow-in only from what exists
        R, sp = 0.0, max(min(sp, a - margin), 0.0)
        avail = a - sp - margin
        normal_out = P - sp / ss
    pre_speed = cfg["pre"]
    hold_head = 0.0
    if normal_out > 0 and normal_out * pre_speed > avail:
        pre_speed = avail / normal_out
        if pre_speed < 0.5:
            pre_speed = 0.5
            hold_head = normal_out - avail / 0.5
            normal_out = avail / 0.5
    # --- after impact.
    post_normal_out = Q - so / ss - f
    if post_normal_out < 0:
        f = max(f + post_normal_out, 0.0)
        post_normal_out = Q - so / ss - f
    if post_normal_out < 0:
        so = max((Q - f) * ss, 0.0)
        post_normal_out = 0.0
    so = min(so, max(clip_dur - a - margin, 0.0))
    avail_post = clip_dur - a - so - margin
    post_speed = cfg["post"]
    hold_tail = 0.0
    if post_normal_out > 0 and post_normal_out * post_speed > avail_post:
        post_speed = max(avail_post, 0.0) / post_normal_out
        if post_speed < 0.5:
            post_speed = 0.5
            hold_tail = post_normal_out - max(avail_post, 0.0) / 0.5
            post_normal_out = max(avail_post, 0.0) / 0.5
    # Slow-out output may have to grow if `so` was clipped by the clip end.
    slow_out_post = so / ss if ss > 0 else 0.0
    hold_tail += max(Q - (slow_out_post + f + post_normal_out + hold_tail), 0.0)

    pieces: list[Piece] = []
    t = 0.0

    def add(kind, s0, s1, out_len):
        nonlocal t
        if out_len <= 1e-9:
            return
        pieces.append(Piece(kind, s0, s1, t, t + out_len))
        t += out_len

    s = a - sp - R * ru - normal_out * pre_speed
    add("freeze", s, s, hold_head)
    add("normal", s, s + normal_out * pre_speed, normal_out)
    add("ramp", a - sp - R * ru, a - sp, R)
    add("slow", a - sp, a, sp / ss if ss else 0)
    add("freeze", a, a, f)
    add("slow", a, a + so, slow_out_post)
    add("normal", a + so, a + so + post_normal_out * post_speed, post_normal_out)
    end_src = pieces[-1].src_end if pieces else a
    add("freeze", end_src, end_src, hold_tail)
    # Absorb float error so pieces sum exactly to P + Q.
    if pieces:
        pieces[-1].out_end = P + Q
    return pieces


def post_pieces(a: float, clip_dur: float, at: float, Q: float, cfg: dict) -> list[Piece]:
    """Pieces after an impact at output time `at` (slow-out, freeze, post-roll), same rules as solve_pieces."""
    body = solve_pieces(a, clip_dur, 1.0, Q, dict(cfg, R=0.0, sp=0.0))
    out = []
    for p in body:
        if p.out_start >= 1.0 - 1e-9:
            out.append(Piece(p.kind, p.src_start, p.src_end, p.out_start - 1.0 + at, p.out_end - 1.0 + at))
    if out:
        out[-1].out_end = at + Q
    return out


def _src_to_out(pieces: list[Piece], src_t: float) -> float | None:
    for p in pieces:
        if p.kind != "freeze" and p.src_start - 1e-6 <= src_t <= p.src_end + 1e-6 and p.src_end > p.src_start:
            return p.out_start + (src_t - p.src_start) / (p.src_end - p.src_start) * (p.out_end - p.out_start)
    return None


def _add_handles(seg: Segment, fps: int) -> None:
    """Extend the first/last piece so transitions can overlap neighbouring shots."""
    head_s, tail_s = seg.head / fps, seg.tail / fps
    for p in seg.pieces:
        p.out_start += head_s
        p.out_end += head_s
    if seg.head:
        first = seg.pieces[0]
        sp = first.speed
        if sp > 0 and first.src_start - head_s * sp >= 0:
            seg.pieces.insert(0, Piece(first.kind, first.src_start - head_s * sp, first.src_start, 0.0, head_s))
        else:
            seg.pieces.insert(0, Piece("freeze", first.src_start, first.src_start, 0.0, head_s))
    if seg.tail:
        last = seg.pieces[-1]
        sp = last.speed
        end = last.out_end
        if sp > 0 and last.src_end + tail_s * sp <= seg.clip_duration - 0.02:
            seg.pieces.append(Piece(last.kind, last.src_end, last.src_end + tail_s * sp, end, end + tail_s))
        else:
            seg.pieces.append(Piece("freeze", last.src_end, last.src_end, end, end + tail_s))
    # Merge adjacent pieces with the same kind and speed (fewer filter branches).
    merged: list[Piece] = []
    for p in seg.pieces:
        q = merged[-1] if merged else None
        if (q and q.kind == p.kind and q.kind != "freeze" and abs(q.src_end - p.src_start) < 1e-6
                and abs(q.speed - p.speed) < 1e-6):
            q.src_end, q.out_end = p.src_end, p.out_end
        else:
            merged.append(p)
    seg.pieces = merged


# ----------------------------------------------------------------------------- Smart Sequence helpers

def _dropped_warning(parts: list[Shot]) -> str:
    n = sum(len(p.kills) for p in parts)
    return (f"{n} earlier kill(s) of a sequence were left out so its final kill reaches the drop "
            "('Preserve full sequences' is off).")


def _place_sequence_group(g: Group, is_best: bool, lay: _Layout, segments: list[Segment], c: float,
                          drop_rel: float | None, whole: bool, warnings: list[str]) -> tuple[bool, float, float]:
    """Place every part of one sequence back to back. Returns (montage done, new cursor, seconds added).

    If the song runs out mid-sequence the music window is extended (when the song has music left)
    instead of dropping kills; if that is impossible the whole sequence is left out with a warning.
    """
    fps = lay.fps
    start_c, start_n, added = c, len(segments), 0.0
    kills = sum(len(s.kills) for s in g.shots)
    for _attempt in range(4):
        del segments[start_n:]
        c, ok = start_c, True
        for i, shot in enumerate(g.shots):
            anchor = is_best and i == len(g.shots) - 1
            seg = lay.place(shot, c, force_impact=drop_rel if anchor else None)
            if seg is None or (seg.cut_out / fps >= lay.D - 1e-6 and i < len(g.shots) - 1):
                ok = False
                break
            segments.append(seg)
            c = seg.cut_out / fps
        if ok:
            break
        need = sum(sum(lay.desired(s)[:2]) for s in g.shots[i:]) * 1.3 + 1.0
        if not whole:
            break
        more = lay.extend(need)
        if not more:
            break
        added += more
    if not ok and whole:
        del segments[start_n:]
        warnings.append(f"A {kills}-kill sequence did not fit in the song and was left out completely "
                        "(no kill was cut out of it). Choose a longer song or duration.")
        return False, start_c, 0.0
    if not ok:
        shown = sum(len(s.shot["kill_ids"]) for s in segments[start_n:])
        if shown < kills:
            warnings.append(f"Only {shown} of {kills} kills of a sequence fit before the end of the song "
                            "('Preserve full sequences' is off).")
        return True, c, added
    if is_best and drop_rel is not None and lay.p.get("composition"):
        last = segments[-1]
        if abs(last.impact_frame / fps - drop_rel) > .51 / fps:
            warnings.append('The strongest play could not reach the detected drop with the available footage.')
    if added:
        over = c - (lay.D - added)
        lay._window(lay.start + c)            # the montage ends where the sequence ends
        warnings.append(f"Montage extended by {over:.1f}s so a {kills}-kill sequence is shown complete.")
        return True, c, over
    return c >= lay.D - 1e-6, c, added


# ----------------------------------------------------------------------------- public API

def build_timeline(groups: list[Group], analysis: dict, preset: dict, *, target_s: float, fps: int,
                   width: int, height: int, music_start: float | None = None, seed: int = 0,
                   editing: dict | None = None) -> Timeline:
    """editing: Smart Sequence settings (sequence.config()); None = Dynamic Montage."""
    fx = preset["effects"]
    beat_sync = fx["beat_sync"].get("enabled", True)
    profile = preset.get('composition') or {}
    start, end = music_window(analysis, target_s, preset["pacing"]["intro_lead_s"], music_start, profile)
    lay = _Layout(analysis, preset, fps, start, end, beat_sync, seq=editing)
    whole = bool(editing and editing["preserve_full_sequences"])   # never drop kills of a sequence
    extended_s = 0.0
    warnings: list[str] = []
    if not groups:
        raise ValueError("No clips match the filters: nothing to put in the montage.")

    # Ordering: build-up → best play on the main drop → strongest first after it → 2nd best last.
    order = preset["selection"].get("order", "build")
    from .music import main_drop
    md = main_drop(analysis)
    drop_rel = (md - start) if beat_sync and md is not None and start < md < end else None
    if profile:
        local_drops = [d for d in analysis['drops'] if start + .15 * lay.D < d['time'] < end - .15 * lay.D]
        if local_drops and beat_sync:
            drop_rel = max(local_drops, key=lambda d: d['strength'])['time'] - start
    ranked = sorted(groups, key=lambda g: g.score, reverse=True)
    best = ranked[0]
    finale = ranked[1] if len(ranked) > 1 else None
    pool_pre = sorted([g for g in groups if g is not best and g is not finale], key=lambda g: g.score)
    hook = None
    if profile and len(ranked) > 2 and order != 'chronological':
        # A readable opening play, with a different story reserved for the climax/finale.
        hook = min(ranked[2:6], key=lambda g: (len(g.shots), len(g.shots[0].kills), -g.score))
        pool_pre = [g for g in pool_pre if g is not hook]
    if order == "chronological":
        queue = sorted(groups, key=lambda g: g.shots[0].epoch_ms)
        best = finale = None
    segments: list[Segment] = []
    c = 0.0
    best_done = best is None
    finale_done = finale is None
    lay.reserved_drop = drop_rel if not best_done else None

    def group_est(g: Group) -> float:
        return sum(sum(lay.desired(s)[:2]) for s in g.shots)

    def time_to_anchor(shots: list[Shot]) -> float:
        return sum(sum(lay.desired(s)[:2]) for s in shots[:-1]) + lay.desired(shots[-1])[0]

    filler_min = preset["pacing"]["min_shot_s"] + 0.8

    def drop_ready(g: Group, c0: float) -> bool:
        """Smart Sequence: start the best sequence once its final kill can reach the drop (simulated
        with the real placement, since a whole sequence cannot be trimmed to fit)."""
        cur = c0
        for i, shot in enumerate(g.shots):
            last = i == len(g.shots) - 1
            seg = lay.place(shot, cur, force_impact=drop_rel if last else None)
            if seg is None:
                return True
            if last:
                return seg.impact_frame / fps >= drop_rel - .51 / fps
            cur = seg.cut_out / fps
        return True

    while c < lay.D - 0.3:
        remaining = lay.D - c
        if hook is not None:
            g, hook = hook, None
        elif order == "chronological":
            if not queue:
                break
            g = queue.pop(0)
        elif not best_done and (drop_rel is None and c >= lay.D * 0.3 or drop_rel is not None and (
                drop_ready(best, c) if editing is not None else
                drop_rel - c <= time_to_anchor(best.shots) + filler_min)):
            # Start the best play now; drop story shots from the front if they cannot fit before the drop.
            story = list(best.shots)
            while not whole and drop_rel is not None and len(story) > 1 and time_to_anchor(story) > drop_rel - c + 0.3:
                story.pop(0)
            if editing and len(story) < len(best.shots):
                warnings.append(_dropped_warning(best.shots[:len(best.shots) - len(story)]))
            best = Group(story, best.score)
            g, best_done = best, True
        elif not finale_done and (remaining <= group_est(finale) * 1.3 or not pool_pre and best_done):
            g, finale_done = finale, True
        elif best_done and pool_pre:
            g = pool_pre.pop()           # after the drop: strongest remaining first
        elif pool_pre:
            g = pool_pre.pop(0)          # before the drop: build up from the weaker plays
        elif not best_done:
            g, best_done = best, True
        elif not finale_done:
            g, finale_done = finale, True
        else:
            break
        if editing is not None and g is not best:
            # A whole sequence cannot be shortened: near the end prefer one that fits the music left.
            room = lay.D - c
            pool = queue if order == "chronological" else pool_pre
            if group_est(g) > room * 1.15 + 1.0:
                fits = [x for x in pool if group_est(x) <= room * 1.15 + 1.0]
                if fits:
                    alt = fits[0] if order == "chronological" else max(fits, key=lambda x: x.score)
                    pool.remove(alt)
                    g = alt
                elif room <= 2.5 and segments:
                    break             # the last shot's ending is stretched to the end instead
                elif pool and min(group_est(x) for x in pool) < group_est(g):
                    alt = min(pool, key=group_est)  # least overrun
                    pool.remove(alt)
                    g = alt
        if g is best:
            lay.reserved_drop = None
            if profile and drop_rel is not None and not whole:
                story = list(g.shots)
                # Snapping an earlier story shot to its cut grid can consume much more
                # time than desired(). Simulate the real layout before promising the drop.
                while len(story) > 1:
                    cursor = c
                    for prefix in story[:-1]:
                        trial = lay.place(prefix, cursor)
                        if trial is None:
                            cursor = lay.D
                            break
                        cursor = trial.cut_out / fps
                    trial = lay.place(story[-1], cursor, force_impact=drop_rel)
                    if trial is not None and abs(trial.impact_frame / fps - drop_rel) <= .51 / fps:
                        break
                    story.pop(0)
                if editing and len(story) < len(g.shots):
                    warnings.append(_dropped_warning(g.shots[:len(g.shots) - len(story)]))
                best = Group(story, best.score)
                g = best
        if editing is not None:
            done, c, added = _place_sequence_group(g, g is best, lay, segments, c, drop_rel, whole, warnings)
            extended_s += added
            if done:
                break
            continue
        for i, shot in enumerate(g.shots):
            is_anchor_shot = g is best and i == len(g.shots) - 1
            seg = lay.place(shot, c, force_impact=drop_rel if is_anchor_shot else None)
            if seg is None:
                break
            segments.append(seg)
            if is_anchor_shot and profile and drop_rel is not None and abs(seg.impact_frame / fps - drop_rel) > .51 / fps:
                warnings.append('The strongest play could not reach the detected drop with the available footage.')
            c = seg.cut_out / fps
            if c >= lay.D - 1e-6:
                break

    if not segments:
        raise ValueError("Could not fit any shot into the music window.")
    end_frame = lay.frame(lay.D)
    last = segments[-1]
    if last.cut_out < end_frame:
        gap = (end_frame - last.cut_out) / fps
        if gap <= 2.5:
            # Stretch the last shot's post-roll to the end of the music phrase.
            imf = last.impact_frame
            shot_kills = last.shot["kill_times"]
            cfg = lay.speed_cfg(last.shot["streak"])
            last.cut_out = end_frame
            if last.shot.get("sequence"):
                # Keep the sequence body (kills and ramps); only the ending gets longer.
                seq = last.shot["sequence"]
                if seq["part"] != seq["parts"] - 1:
                    cfg = dict(NATURAL)
                P = (imf - last.cut_in) / fps
                last.pieces = [p for p in last.pieces if p.out_end <= P + 1e-9] + post_pieces(
                    shot_kills[-1], last.clip_duration, P, (end_frame - imf) / fps, cfg)
            else:
                last.pieces = solve_pieces(shot_kills[-1], last.clip_duration, (imf - last.cut_in) / fps,
                                           (end_frame - imf) / fps, cfg)
        else:
            warnings.append(f"Not enough matching clips: montage is {last.cut_out / fps:.1f}s instead of "
                            f"{lay.D:.1f}s. Loosen the filters or lower the minimum kill count.")
            end_frame = last.cut_out

    # Transitions and handles.
    tcfg = fx["transitions"]
    types = tcfg.get("types") or ["cut"]
    if not tcfg.get("enabled", True):
        types = ["cut"]
    for k, seg in enumerate(segments):
        seg.index = k
        if k == 0:
            continue
        cut_t = seg.cut_in / fps
        on_drop = any(abs(cut_t - d) < 1.5 / fps for d in lay.drops)
        if profile:
            # Real editorial accents: most changes stay readable hard cuts; stylized
            # transitions occur on a phrase boundary, never just from a random clip id.
            phrase = any(abs(cut_t - b) <= 1 / fps for b in lay.downbeats)
            e = _energy_at(analysis, start + cut_t)
            kind = ('flash' if on_drop and 'flash' in types else
                    'dissolve' if phrase and e < .5 and 'dissolve' in types else
                    'whip' if phrase and e > .75 and 'whip' in types and k % 3 == 0 else 'cut')
        else:
            kind = "flash" if on_drop and "flash" in types else _stable_pick(types, seg.shot["shot_id"])
        n = 1 if kind == "cut" else max(2, int(round(tcfg.get("duration_s", 0.2) * fps)))
        prev = segments[k - 1]
        if seg.shot.get("sequence") and prev.shot.get("sequence", {}).get("id") == seg.shot["sequence"]["id"]:
            kind = "cut"      # internal cut inside one sequence: always a clean hard cut
        # Keep every shot at least 2 frames longer than its transitions.
        n = min(n, max(1, (prev.cut_out - prev.cut_in) // 2), max(1, (seg.cut_out - seg.cut_in) // 2))
        prev.tail = math.ceil(n / 2)
        seg.head = n - prev.tail
        kind = kind if n > 1 else "cut"
        seg.transition_in = {"type": kind, "xfade": XFADE_TYPES.get(kind, "fade"), "frames": n}
        prev.transition_out = {"type": kind, "frames": n}
    for seg in segments:
        _add_handles(seg, fps)
        if seg.shot.get('cropped_kill_ids'):
            warnings.append(f"Shot {seg.index + 1}: {len(seg.shot['cropped_kill_ids'])} earlier event(s) did not fit; "
                            'they are excluded from the displayed counts and usage history.')
        cut_local = seg.head / fps
        kills_meta = seg.shot.get("kills_meta", [])
        for j, kt in enumerate(seg.shot["kill_times"]):
            out_t = _src_to_out(seg.pieces, kt)
            if j == len(seg.shot["kill_times"]) - 1:
                out_t = (seg.impact_frame - seg.cut_in) / fps + cut_local
            if out_t is None:
                continue
            meta = kills_meta[j] if j < len(kills_meta) else {}
            seg.events.append({"t": round(out_t, 4), "anchor": j == len(seg.shot["kill_times"]) - 1,
                               "streak": meta.get("streak", 1), "headshot": meta.get("headshot", False),
                               'kill_id': meta.get('kill_id'), 'source_time': kt})

    badges = []
    style = preset["overlay_style"]
    for seg in segments:
        for ev in seg.events:
            t = seg.start_frame / fps + ev["t"]
            label = STREAK_BADGES.get(ev["streak"]) if ev["anchor"] or ev["streak"] >= 3 else None
            if label or (ev["headshot"] and style.get("show_headshots", True)):
                badges.append({"t": round(t, 3), "label": label, "headshot": ev["headshot"],
                               "streak": ev["streak"]})

    return Timeline(
        fps=fps, width=width, height=height, duration_frames=end_frame,
        music={"path": analysis["path"], "start": start, "end": start + end_frame / fps, "bpm": analysis["bpm"]},
        segments=segments, badges=badges, beats=lay.beats, drops=lay.drops, warnings=warnings,
        structure={'seed': seed, 'profile': profile, 'climax': drop_rel,
                   **({'editing': {'mode': 'smart', **editing, 'extended_s': round(extended_s, 3)}} if editing else {}),
                   'sections': analysis.get('sections', []), 'confidence': analysis.get('confidence')},
    )
