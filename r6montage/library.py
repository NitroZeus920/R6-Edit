"""Turn Medal clips into a de-duplicated kill library with round streaks ("plays")."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

DUPLICATE_TOLERANCE_MS = 150
STREAK_LABELS = {"Kill": None, "3K": 3, "4K": 4, "Ace": 5}


@dataclass
class Source:
    clip_id: str
    video_path: str
    time_s: float
    approximate: bool
    duration_s: float

    @property
    def pre_room(self) -> float:
        return self.time_s

    @property
    def post_room(self) -> float:
        return self.duration_s - self.time_s


@dataclass
class Kill:
    kill_id: str
    epoch_ms: int
    label: str
    headshot: bool
    operator: str | None
    map: str | None
    mode: str | None
    session_id: str | None
    sources: list[Source]
    streak: int = 1
    play_id: str = ""
    audio_tracks: list[dict] = field(default_factory=list)

    @property
    def best(self) -> Source:
        return self.sources[0]

    @property
    def date(self) -> str:
        return datetime.fromtimestamp(self.epoch_ms / 1000).strftime("%Y-%m-%d")

    def source_for(self, clip_id: str) -> Source | None:
        return next((s for s in self.sources if s.clip_id == clip_id), None)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["date"] = self.date
        return d


def _context_score(src: Source) -> float:
    # Prefer exact timestamps, then the clip with the most usable context around the kill.
    return (0 if src.approximate else 10) + min(src.pre_room, 4.0) + min(src.post_room, 3.0)


def build_kills(document: dict, kill_time_offset_s: float = 0.0, require_video: bool = True) -> list[Kill]:
    """One Kill per real kill, even when overlapping clips recorded it more than once."""
    raw = []
    for clip in document["clips"]:
        if require_video and not (clip.get("video_path") and Path(clip["video_path"]).is_file()):
            continue
        for k in clip["kills"]:
            raw.append((k, clip))
    raw.sort(key=lambda kc: kc[0]["epoch_ms"])

    kills: list[Kill] = []
    for k, clip in raw:
        time_s = min(max(k["time_s"] + kill_time_offset_s, 0.0), clip["duration_s"])
        src = Source(clip["clip_id"], clip["video_path"], time_s, k["time_is_approximate"], clip["duration_s"])
        last = kills[-1] if kills else None
        if last and abs(k["epoch_ms"] - last.epoch_ms) <= DUPLICATE_TOLERANCE_MS:
            last.sources.append(src)
            last.headshot = last.headshot or k["headshot"]
            if (STREAK_LABELS.get(k["label"]) or 0) > (STREAK_LABELS.get(last.label) or 0):
                last.label = k["label"]
            continue
        kills.append(Kill(
            kill_id=str(k["epoch_ms"]), epoch_ms=k["epoch_ms"], label=k["label"], headshot=k["headshot"],
            operator=clip.get("operator"), map=clip.get("map"), mode=clip.get("mode"),
            session_id=clip.get("session_id"), sources=[src], audio_tracks=clip.get("audio_tracks", []),
        ))
    for kill in kills:
        kill.sources.sort(key=_context_score, reverse=True)
    _assign_plays(kills, _death_times(document))
    return kills


def _death_times(document: dict) -> list[int]:
    deaths = sorted({e["epoch_ms"] for c in document["clips"] for e in c.get("other_events", [])
                     if e["type"] in ("Death",)})
    return deaths


def _assign_plays(kills: list[Kill], deaths: list[int], round_gap_ms: int = 240_000) -> None:
    """Rebuild round streaks: Medal labels the 3rd+ kill of a round 3K/4K/Ace, earlier ones 'Kill'."""
    play_no = 0
    prev: Kill | None = None
    for kill in kills:
        fixed = STREAK_LABELS.get(kill.label)
        same_round = (
            prev is not None
            and prev.session_id == kill.session_id
            and kill.epoch_ms - prev.epoch_ms <= round_gap_ms
            and not any(prev.epoch_ms < d < kill.epoch_ms for d in deaths)
        )
        if fixed:
            # 3K/4K/Ace continue the round if the previous kill fits, otherwise earlier kills were not recorded.
            if same_round and prev.streak == fixed - 1:
                kill.play_id = prev.play_id
            else:
                play_no += 1
                kill.play_id = f"p{play_no}"
            kill.streak = fixed
        elif same_round and prev.streak == 1:
            kill.streak, kill.play_id = 2, prev.play_id
        else:
            play_no += 1
            kill.streak, kill.play_id = 1, f"p{play_no}"
        prev = kill


def library_stats(kills: list[Kill]) -> dict:
    def counts(values):
        out: dict[str, int] = {}
        for v in values:
            if v:
                out[v] = out.get(v, 0) + 1
        return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))

    plays: dict[str, int] = {}
    for k in kills:
        plays[k.play_id] = max(plays.get(k.play_id, 0), k.streak)
    return {
        "kills": len(kills),
        "headshots": sum(k.headshot for k in kills),
        "plays": len(plays),
        "aces": sum(1 for s in plays.values() if s >= 5),
        "four_k": sum(1 for s in plays.values() if s == 4),
        "three_k": sum(1 for s in plays.values() if s == 3),
        "operators": counts(k.operator for k in kills),
        "maps": counts(k.map for k in kills),
        "first_date": min((k.date for k in kills), default=None),
        "last_date": max((k.date for k in kills), default=None),
    }
