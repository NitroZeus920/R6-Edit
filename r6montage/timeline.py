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

from .selection import Group, Shot

STREAK_BADGES = {2: "DOUBLE", 3: "3K", 4: "4K", 5: "ACE"}
XFADE_TYPES = {
    "cut": "fade", "flash": "fadewhite", "zoom": "zoomin", "whip": "smoothleft",
    "dissolve": "dissolve", "dip": "fadeblack", "blur": "hblur",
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


def music_window(analysis: dict, target_s: float, lead_s: float, start: float | None = None) -> tuple[float, float]:
    """Pick [start, end) of the song so the main drop arrives after a short lead-in."""
    from .music import main_drop

    dur = analysis["duration"]
    target = min(target_s, dur - 0.25)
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

class _Layout:
    def __init__(self, analysis: dict, preset: dict, fps: int, start: float, end: float, beat_sync: bool):
        self.a, self.p, self.fps = analysis, preset, fps
        self.start, self.D = start, end - start
        self.beat_sync = beat_sync
        rel = lambda xs: [x - start for x in xs if start - 1e-6 <= x <= end + 1e-6]
        self.beats = rel(analysis["beats"])
        self.downbeats = rel(analysis["downbeats"])
        self.drops = [d["time"] - start for d in analysis["drops"] if start + 0.5 < d["time"] < end - 0.5]
        self.reserved_drop: float | None = None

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

    def speed_cfg(self, streak: int) -> dict:
        s = self.p["speed"]
        fx = self.p["effects"]
        enabled = s.get("enabled", True) and fx["speed_ramp"].get("enabled", True)
        freeze = fx["freeze"]
        f = freeze["duration_s"] if freeze.get("enabled") and streak >= freeze.get("min_streak", 3) else 0.0
        if not enabled:
            return {"pre": 1.0, "ru": 1.0, "R": 0.0, "ss": 1.0, "sp": 0.0, "so": 0.0, "post": 1.0, "f": f}
        return {"pre": s["pre_speed"], "ru": s["ramp_up_speed"], "R": s["ramp_up_s"], "ss": s["slow_speed"],
                "sp": s["slow_pre_s"], "so": s["slow_post_s"], "post": s["post_speed"], "f": f}

    def desired(self, shot: Shot) -> tuple[float, float, dict]:
        pc = self.p["pacing"]
        cfg = self.speed_cfg(shot.streak)
        a, first = shot.anchor_time, shot.kill_times[0]
        src_pre = (a - first) + pc["context_pre_s"]
        src_post = pc["context_post_s"]
        normal_pre = max(src_pre - cfg["sp"] - cfg["R"] * cfg["ru"], 0)
        out_pre = normal_pre / cfg["pre"] + cfg["R"] + cfg["sp"] / cfg["ss"]
        out_post = cfg["so"] / cfg["ss"] + cfg["f"] + max(src_post - cfg["so"], 0) / cfg["post"]
        return out_pre, out_post, cfg

    def place(self, shot: Shot, c: float, force_impact: float | None = None,
              must_end: bool = False) -> Segment | None:
        pc = self.p["pacing"]
        out_pre, out_post, cfg = self.desired(shot)
        min_pre = cfg["sp"] / cfg["ss"] + cfg["R"] + 0.15
        max_pre = out_pre * 1.6 + 0.4
        min_post = cfg["so"] / cfg["ss"] + cfg["f"] + 0.2
        if c + min_pre + min_post > self.D + 1e-6:
            # Little music left: a compact version of the shot (no freeze, half-length slow-mo).
            cfg = dict(cfg, f=0.0, sp=cfg["sp"] / 2, so=cfg["so"] / 2)
            out_pre, out_post = min(out_pre, (self.D - c) * 0.55), min(out_post, (self.D - c) * 0.45)
            min_pre = cfg["sp"] / cfg["ss"] + cfg["R"] + 0.15
            min_post = cfg["so"] / cfg["ss"] + 0.2
            if c + min_pre + min_post > self.D + 1e-6:
                return None

        # Impact: the beat closest to where the footage wants it (or the drop, if reachable).
        target = c + out_pre
        # A forced impact (the drop) may take a longer lead-up, as long as the clip has the footage.
        force_max = c + min(out_pre + 4.5, shot.anchor_time / max(cfg["pre"], 0.5) * 0.95 + min_pre)
        if force_impact is not None and c + min_pre <= force_impact <= force_max:
            impact = force_impact
        else:
            cands = [b for b in self.beats if c + min_pre <= b <= min(c + max_pre, self.D - min_post)]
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


# ----------------------------------------------------------------------------- public API

def build_timeline(groups: list[Group], analysis: dict, preset: dict, *, target_s: float, fps: int,
                   width: int, height: int, music_start: float | None = None) -> Timeline:
    fx = preset["effects"]
    beat_sync = fx["beat_sync"].get("enabled", True)
    start, end = music_window(analysis, target_s, preset["pacing"]["intro_lead_s"], music_start)
    lay = _Layout(analysis, preset, fps, start, end, beat_sync)
    warnings: list[str] = []
    if not groups:
        raise ValueError("No clips match the filters: nothing to put in the montage.")

    # Ordering: build-up → best play on the main drop → strongest first after it → 2nd best last.
    order = preset["selection"].get("order", "build")
    from .music import main_drop
    md = main_drop(analysis)
    drop_rel = (md - start) if md is not None and start < md < end else None
    ranked = sorted(groups, key=lambda g: g.score, reverse=True)
    best = ranked[0]
    finale = ranked[1] if len(ranked) > 1 else None
    pool_pre = sorted([g for g in groups if g is not best and g is not finale], key=lambda g: g.score)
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

    while c < lay.D - 0.3:
        remaining = lay.D - c
        if order == "chronological":
            if not queue:
                break
            g = queue.pop(0)
        elif not best_done and (drop_rel is None and c >= lay.D * 0.3 or
                                drop_rel is not None and drop_rel - c <= time_to_anchor(best.shots) + filler_min):
            # Start the best play now; drop story shots from the front if they cannot fit before the drop.
            story = list(best.shots)
            while drop_rel is not None and len(story) > 1 and time_to_anchor(story) > drop_rel - c + 0.3:
                story.pop(0)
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
        if g is best:
            lay.reserved_drop = None
        for i, shot in enumerate(g.shots):
            is_anchor_shot = g is best and i == len(g.shots) - 1
            seg = lay.place(shot, c, force_impact=drop_rel if is_anchor_shot else None)
            if seg is None:
                break
            segments.append(seg)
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
        kind = "flash" if on_drop and "flash" in types else _stable_pick(types, seg.shot["shot_id"])
        n = 1 if kind == "cut" else max(2, int(round(tcfg.get("duration_s", 0.2) * fps)))
        prev = segments[k - 1]
        # Keep every shot at least 2 frames longer than its transitions.
        n = min(n, max(1, (prev.cut_out - prev.cut_in) // 2), max(1, (seg.cut_out - seg.cut_in) // 2))
        prev.tail = math.ceil(n / 2)
        seg.head = n - prev.tail
        seg.transition_in = {"type": kind if n > 1 else "cut", "xfade": XFADE_TYPES.get(kind, "fade"), "frames": n}
    for seg in segments:
        _add_handles(seg, fps)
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
                               "streak": meta.get("streak", 1), "headshot": meta.get("headshot", False)})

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
    )
