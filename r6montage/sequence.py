"""Smart Sequence editing: a multikill round told as one continuous unit from one recording.

Dynamic Montage (selection.select_groups) treats kills as separate highlights. Smart Sequence
instead groups the kills of a round (Medal's streak labels, session, kill times and deaths,
see library._assign_plays) and keeps them together, in order, from a single source recording:

    lead-in ── KILL 1 ── »» fast downtime »» ── KILL 2 ── [clean cut] ── lead-in ── KILL 3 (impact)

Kills play at natural speed; the downtime between them is sped up with eased ramps (up to
max_speed) and returns to 1x before the next kill. A gap that would still be long at max_speed
becomes a clean internal cut inside the same recording. The final kill keeps the visual preset's
impact treatment (slow motion, freeze). Everything is deterministic and game-agnostic: an adapter
for another game only has to provide Kill objects with play ids, times and sources.
"""

from __future__ import annotations

from dataclasses import replace

from .library import Kill
from .selection import Group, Shot, pick_groups, score_shot

MODES = ("smart", "dynamic")

DEFAULTS = {
    "max_speed": 4.0,              # fastest downtime playback (1 = never speed up, cut instead)
    "max_gap_s": 120.0,            # kills further apart are not treated as one sequence
    "allow_internal_cuts": True,   # long downtime becomes a clean cut inside the same recording
    "prioritize_multikills": True, # complete 3K/4K/Ace sequences are preferred when selecting
    "preserve_full_sequences": True,  # never drop kills of a chosen sequence (extend instead)
    "cut_after_s": 2.5,            # downtime still longer than this at max_speed is cut
    "kill_pre_s": 0.9,             # natural-speed lead-in before every kill
    "kill_post_s": 0.5,            # natural-speed follow-through after an intermediate kill
    "multikill_bonus": 0.25,       # score bonus (fraction) for a complete 3K+ sequence
}
_RANGES = {"max_speed": (1.0, 8.0), "max_gap_s": (3.0, 600.0), "cut_after_s": (0.5, 10.0),
           "kill_pre_s": (0.3, 3.0), "kill_post_s": (0.2, 3.0), "multikill_bonus": (0.0, 2.0)}
_FLAGS = ("allow_internal_cuts", "prioritize_multikills", "preserve_full_sequences")


def config(overrides: dict | None = None) -> dict:
    """Validated Smart Sequence settings (defaults + user overrides)."""
    cfg = dict(DEFAULTS)
    for key, value in (overrides or {}).items():
        if key not in DEFAULTS:
            raise ValueError(f"Unknown Smart Sequence setting: {key}")
        if key in _FLAGS:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false.")
        else:
            lo, hi = _RANGES[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
                raise ValueError(f"{key} must be a number between {lo:g} and {hi:g}.")
            value = float(value)
        cfg[key] = value
    return cfg


# ----------------------------------------------------------------------------- grouping

def _context(kills: list[Kill], clip_id: str) -> float:
    first, last = kills[0].source_for(clip_id), kills[-1].source_for(clip_id)
    exact = sum(not k.source_for(clip_id).approximate for k in kills)
    return exact * 10 + min(first.pre_room, 4.0) + min(last.post_room, 3.0)


def _runs(play: list[Kill], max_gap_s: float) -> list[list[Kill]]:
    """Split a round where kills are too far apart or no single recording holds them all."""
    runs: list[list[Kill]] = []
    common: set[str] = set()
    for kill in play:
        clips = {s.clip_id for s in kill.sources}
        if runs and (kill.epoch_ms - runs[-1][-1].epoch_ms) / 1000 <= max_gap_s and common & clips:
            runs[-1].append(kill)
            common &= clips
        else:
            runs.append([kill])
            common = clips
    return runs


def build_sequences(kills: list[Kill], cfg: dict) -> list[Shot]:
    """One Shot per sequence: every kill of the run, chronological, from one recording."""
    plays: dict[str, list[Kill]] = {}
    for k in kills:
        plays.setdefault(k.play_id, []).append(k)
    out: list[Shot] = []
    for play_id, play in plays.items():
        play.sort(key=lambda k: k.epoch_ms)
        runs = _runs(play, cfg["max_gap_s"])
        for run in runs:
            common = set.intersection(*({s.clip_id for s in k.sources} for k in run))
            clip_id = max(sorted(common), key=lambda c: _context(run, c))
            src = run[-1].source_for(clip_id)
            shot = Shot(shot_id=f"{run[0].kill_id}-{len(run)}", kills=run, clip_id=clip_id,
                        video_path=src.video_path, kill_times=[k.source_for(clip_id).time_s for k in run],
                        clip_duration=src.duration_s, play_id=play_id, kind="sequence")
            shot.seq = {"id": shot.shot_id, "part": 0, "parts": 1, "complete": len(runs) == 1,
                        "kills": len(run)}
            out.append(shot)
    return out


def split_parts(shot: Shot, cfg: dict) -> list[Shot]:
    """Parts of one sequence, separated by clean internal cuts at downtime too long to speed up."""
    pre, post, vmax = cfg["kill_pre_s"], cfg["kill_post_s"], cfg["max_speed"]
    bounds = [0]
    for j in range(1, len(shot.kills)):
        downtime = shot.kill_times[j] - shot.kill_times[j - 1] - pre - post
        if cfg["allow_internal_cuts"] and downtime / vmax > cfg["cut_after_s"]:
            bounds.append(j)
    bounds.append(len(shot.kills))
    parts = []
    for i, (a, b) in enumerate(zip(bounds, bounds[1:])):
        part = replace(shot, kills=shot.kills[a:b], kill_times=shot.kill_times[a:b], breakdown=dict(shot.breakdown),
                       seq=dict(shot.seq, part=i, parts=len(bounds) - 1))
        part.shot_id = f"{shot.shot_id}.{i}" if len(bounds) > 2 else shot.shot_id
        parts.append(part)
    return parts


def downtime_out(gap_s: float, cfg: dict) -> float:
    """Shortest output time for gap_s seconds of downtime (at max speed)."""
    return max(gap_s, 0.0) / cfg["max_speed"]


def estimate_part_seconds(part: Shot, preset: dict, cfg: dict) -> float:
    pc, sp = preset["pacing"], preset["speed"]
    final = part.seq.get("part", 0) == part.seq.get("parts", 1) - 1
    t = part.kill_times
    est = min(pc["context_pre_s"], t[0])
    for a, b in zip(t, t[1:]):
        gap = b - a - cfg["kill_pre_s"] - cfg["kill_post_s"]
        est += (b - a) if gap <= 0 else cfg["kill_pre_s"] + cfg["kill_post_s"] + downtime_out(gap, cfg)
    if final:
        est += pc["context_post_s"]
        if sp.get("enabled", True):
            est += (sp["slow_pre_s"] + sp["slow_post_s"]) * (1 / sp["slow_speed"] - 1)
    else:
        est += cfg["kill_post_s"] + 0.2
    return est


def estimate_seconds(group: Group, preset: dict, cfg: dict) -> float:
    return sum(estimate_part_seconds(p, preset, cfg) for p in group.shots)


def select_sequences(kills: list[Kill], preset: dict, target_s: float, cfg: dict,
                     used: dict[str, int] | None = None, avoid_used: bool = False, seed: int = 0) -> list[Group]:
    """Smart Sequence counterpart of selection.select_groups: one Group per sequence (its parts)."""
    seqs = build_sequences(kills, cfg)
    for s in seqs:
        score_shot(s, preset["scoring"], used)
        if cfg["prioritize_multikills"] and s.seq["complete"] and s.streak >= 3:
            s.breakdown["complete_sequence"] = round(abs(s.score) * cfg["multikill_bonus"], 1)
            s.score += abs(s.score) * cfg["multikill_bonus"]
    if avoid_used and used:
        fresh = [s for s in seqs if not any(k.kill_id in used for k in s.kills)]
        if sum(estimate_seconds(Group(split_parts(s, cfg), 0), preset, cfg) for s in fresh) >= target_s:
            seqs = fresh
    candidates = []
    for s in seqs:
        parts = split_parts(s, cfg)
        for p in parts:
            p.score, p.seq["est_s"] = s.score, round(estimate_part_seconds(p, preset, cfg), 3)
        candidates.append(Group(parts, s.score))
    # A sequence is never shortened, so one far longer than the montage cannot be used at all;
    # leave such sequences out while shorter ones exist (very short montages).
    fit = [g for g in candidates if estimate_seconds(g, preset, cfg) <= target_s * 1.25 + 2.0]
    if fit:
        candidates = fit
    return pick_groups(candidates, preset, target_s, seed, lambda g: estimate_seconds(g, preset, cfg))
