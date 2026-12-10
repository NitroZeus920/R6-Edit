"""Score kills, group them into shots and pick enough shots for a montage.

A *shot* is one continuous piece of one source clip around one or more kills that happen
close together (a fast double, a spray-down 3K). Its *anchor* is the kill that lands on
the beat: the last, highest-streak kill of the shot.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .library import Kill


@dataclass
class Shot:
    shot_id: str
    kills: list[Kill]
    clip_id: str
    video_path: str
    kill_times: list[float]        # seconds into the source clip, ascending
    clip_duration: float
    play_id: str
    score: float = 0.0
    breakdown: dict = field(default_factory=dict)
    kind: str = "shot"             # "sequence": one part of a Smart Sequence (see sequence.py)
    seq: dict = field(default_factory=dict)

    @property
    def anchor(self) -> Kill:
        return self.kills[-1]

    @property
    def anchor_time(self) -> float:
        return self.kill_times[-1]

    @property
    def streak(self) -> int:
        return max(k.streak for k in self.kills)

    @property
    def operator(self):
        return self.anchor.operator

    @property
    def map(self):
        return self.anchor.map

    @property
    def epoch_ms(self) -> int:
        return self.kills[0].epoch_ms

    def describe(self) -> dict:
        return {
            "shot_id": self.shot_id, "kill_ids": [k.kill_id for k in self.kills], "streak": self.streak,
            "headshots": sum(k.headshot for k in self.kills), "operator": self.operator, "map": self.map,
            "date": self.anchor.date, "clip_id": self.clip_id, "video_path": self.video_path,
            "kill_times": self.kill_times, "score": round(self.score, 1), "breakdown": self.breakdown,
            "kills_meta": [{"kill_id": k.kill_id, "streak": k.streak, "headshot": k.headshot, "label": k.label}
                           for k in self.kills],
            "clip_duration": self.clip_duration,
            'approximate': any(k.source_for(self.clip_id).approximate for k in self.kills),
            **({"sequence": dict(self.seq)} if self.kind == "sequence" else {}),
        }


@dataclass
class Group:
    """Shots kept together in timeline order (a multikill told as a short story, or one shot)."""
    shots: list[Shot]
    score: float

    @property
    def kill_ids(self) -> list[str]:
        return [k.kill_id for s in self.shots for k in s.kills]


def build_shots(kills: list[Kill], cluster_gap_s: float) -> list[Shot]:
    plays: dict[str, list[Kill]] = {}
    for k in kills:
        plays.setdefault(k.play_id, []).append(k)
    shots: list[Shot] = []
    for play_id, play_kills in plays.items():
        play_kills.sort(key=lambda k: k.epoch_ms)
        cluster: list[Kill] = []
        common: set[str] = set()
        for kill in play_kills:
            clips = {s.clip_id for s in kill.sources}
            if cluster and (kill.epoch_ms - cluster[-1].epoch_ms) / 1000 <= cluster_gap_s and common & clips:
                cluster.append(kill)
                common &= clips
                continue
            if cluster:
                shots.append(_make_shot(cluster, common))
            cluster, common = [kill], clips
        if cluster:
            shots.append(_make_shot(cluster, common))
    return shots


def _make_shot(cluster: list[Kill], common: set[str]) -> Shot:
    # Use the clip with the best context for the anchor among clips holding every kill of the cluster.
    anchor = cluster[-1]
    source = next(s for s in anchor.sources if s.clip_id in common)
    times = [k.source_for(source.clip_id).time_s for k in cluster]
    return Shot(
        shot_id=f"{cluster[0].kill_id}-{len(cluster)}", kills=cluster, clip_id=source.clip_id,
        video_path=source.video_path, kill_times=times, clip_duration=source.duration_s, play_id=anchor.play_id,
    )


def score_shot(shot: Shot, cfg: dict, used: dict[str, int] | None = None) -> float:
    streak_bonus = {int(k): v for k, v in cfg["streak_bonus"].items()}
    parts = {"kills": 0.0, "headshots": 0.0, "streak": 0.0, "fast": 0.0, "used": 0.0}
    for k in shot.kills:
        parts["kills"] += cfg["kill"]
        parts["headshots"] += cfg["headshot"] if k.headshot else 0
        parts["streak"] += streak_bonus.get(k.streak, 0)
    for a, b in zip(shot.kills, shot.kills[1:]):
        gap = (b.epoch_ms - a.epoch_ms) / 1000
        if gap <= cfg["fast_kill_window_s"]:
            # Faster follow-ups score more: full bonus at 0 s, half at the window edge.
            parts["fast"] += cfg["fast_kill_bonus"] * (1 - 0.5 * gap / cfg["fast_kill_window_s"])
    if used:
        parts["used"] = -cfg["recently_used_penalty"] * max(used.get(k.kill_id, 0) for k in shot.kills)
    shot.breakdown = {k: round(v, 1) for k, v in parts.items() if v}
    shot.score = sum(parts.values())
    return shot.score


def filter_kills(kills: list[Kill], *, date_from=None, date_to=None, operators=None, maps=None,
                 min_kills: int = 1) -> list[Kill]:
    """min_kills is the round streak a play needs (3 = only 3K, 4K and aces)."""
    best: dict[str, int] = {}
    for k in kills:
        best[k.play_id] = max(best.get(k.play_id, 0), k.streak)
    ops = {o.lower() for o in operators or []}
    mps = {m.lower() for m in maps or []}
    out = []
    for k in kills:
        if date_from and k.date < date_from:
            continue
        if date_to and k.date > date_to:
            continue
        if ops and (k.operator or "").lower() not in ops:
            continue
        if mps and (k.map or "").lower() not in mps:
            continue
        if best[k.play_id] < min_kills:
            continue
        out.append(k)
    return out


def estimate_shot_seconds(shot: Shot, preset: dict) -> float:
    p, s = preset["pacing"], preset["speed"]
    span = shot.kill_times[-1] - shot.kill_times[0]
    est = p["context_pre_s"] + span + p["context_post_s"]
    if s.get("enabled", True):
        est += (s["slow_pre_s"] + s["slow_post_s"]) * (1 / s["slow_speed"] - 1)
    return min(max(est, p["min_shot_s"]), p["max_shot_s"] + span)


def select_groups(kills: list[Kill], preset: dict, target_s: float, used: dict[str, int] | None = None,
                  avoid_used: bool = False, seed: int = 0) -> list[Group]:
    """Greedy pick by score with diversity penalties, until the montage length is covered."""
    sel, cfg = preset["selection"], preset["scoring"]
    shots = build_shots(kills, sel["cluster_gap_s"])
    for shot in shots:
        score_shot(shot, cfg, used)
    if avoid_used and used:
        fresh = [s for s in shots if not any(k.kill_id in used for k in s.kills)]
        if sum(estimate_shot_seconds(s, preset) for s in fresh) >= target_s:
            shots = fresh

    by_play: dict[str, list[Shot]] = {}
    for s in shots:
        by_play.setdefault(s.play_id, []).append(s)
    for lst in by_play.values():
        lst.sort(key=lambda s: s.epoch_ms)

    candidates: list[Group] = []
    for play_id, lst in by_play.items():
        streak = max(s.streak for s in lst)
        if streak >= sel["story_min_streak"] and len(lst) > 1:
            story = lst[-sel["max_shots_per_play"]:]
            candidates.append(Group(story, sum(s.score for s in story)))
        else:
            for s in lst:
                candidates.append(Group([s], s.score))

    return pick_groups(candidates, preset, target_s, seed,
                       lambda g: sum(estimate_shot_seconds(s, preset) for s in g.shots))


def pick_groups(candidates: list[Group], preset: dict, target_s: float, seed: int, estimate) -> list[Group]:
    """Greedy pick by score with operator/map/round diversity penalties and no overlapping moments,
    until the montage length (estimate(group) seconds each) is covered. Shared by both editing modes."""
    cfg = preset["scoring"]
    chosen: list[Group] = []
    used_plays: set[str] = set()
    op_count: dict[str, int] = {}
    map_count: dict[str, int] = {}
    total = 0.0
    budget = target_s * 1.5 + 6  # spare groups: beat snapping and drop scheduling use footage unevenly
    remaining = list(candidates)
    pre_ms = (preset["pacing"]["context_pre_s"] + 1.0) * 1000
    post_ms = (preset["pacing"]["context_post_s"] + 1.0) * 1000
    windows: list[tuple[float, float]] = []

    def overlaps_chosen(g: Group) -> bool:
        lo = g.shots[0].kills[0].epoch_ms - pre_ms
        hi = g.shots[-1].kills[-1].epoch_ms + post_ms
        return any(lo < b and a < hi for a, b in windows)

    while remaining and total < budget:
        remaining = [g for g in remaining if not overlaps_chosen(g)]
        if not remaining:
            break
        def adjusted(g: Group) -> float:
            a = g.shots[-1]
            penalty = cfg["operator_repeat_penalty"] * op_count.get(a.operator, 0)
            penalty += cfg["map_repeat_penalty"] * map_count.get(a.map, 0)
            # Two separate shots from the same round are allowed but discouraged.
            penalty += 15 if any(s.play_id in used_plays for s in g.shots) else 0
            from .composition import unit_random
            variation = preset.get('composition', {}).get('variation', 0.)
            # Bounded variation: ranking remains driven by the play, never arbitrary shuffling.
            jitter = (unit_random(seed, g.shots[0].shot_id) - .5) * 2 * variation * max(g.score, 10)
            return g.score - penalty + jitter
        remaining.sort(key=lambda g: (adjusted(g), -g.shots[0].epoch_ms), reverse=True)
        g = remaining.pop(0)
        chosen.append(g)
        windows.append((g.shots[0].kills[0].epoch_ms - pre_ms, g.shots[-1].kills[-1].epoch_ms + post_ms))
        for s in g.shots:
            used_plays.add(s.play_id)
            op_count[s.operator] = op_count.get(s.operator, 0) + 1
            map_count[s.map] = map_count.get(s.map, 0) + 1
        total += estimate(g)
    return chosen
