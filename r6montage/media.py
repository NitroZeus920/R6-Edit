"""Probe Medal clips: separate audio tracks (game, mic, Discord) and video properties."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

from . import tools
from .config import cache_dir, load_settings

ROLE_PATTERNS = [
    ("mic", ("microphone", "mic")),
    ("discord", ("discord",)),
    ("medal", ("medalencoder",)),
    ("mixed", ("all audio",)),
]


def classify_track(title: str | None) -> str:
    t = (title or "").lower()
    for role, needles in ROLE_PATTERNS:
        if any(n in t for n in needles):
            return role
    return "game" if t else "unknown"


def probe_clip(path: str | Path, settings: dict | None = None) -> dict:
    """Cached ffprobe summary: duration, size, fps and audio tracks with roles."""
    path = Path(path)
    st = path.stat()
    key = f"{path.name}_{st.st_size}_{st.st_mtime_ns}"
    cache_file = cache_dir(settings or load_settings(), "probe") / f"{abs(hash(key)) % 10**12}_{st.st_size}.json"
    if cache_file.is_file():
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if data.get("key") == key:
            return data
    info = tools.probe(path)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    num, den = (int(x) for x in video.get("avg_frame_rate", "30/1").split("/"))
    tracks = []
    for rel, s in enumerate(x for x in info["streams"] if x["codec_type"] == "audio"):
        title = (s.get("tags") or {}).get("title") or (s.get("tags") or {}).get("handler_name")
        tracks.append({"audio_index": rel, "stream_index": s["index"], "title": title,
                       "role": classify_track(title), "channels": s.get("channels"),
                       "sample_rate": int(s.get("sample_rate", 48000))})
    # A clip with one unnamed track is a plain recording: treat it as game audio.
    if len(tracks) == 1 and tracks[0]["role"] in ("unknown", "mixed"):
        tracks[0]["role"] = "game"
    data = {
        "key": key, "duration": float(info["format"]["duration"]),
        "width": video["width"], "height": video["height"], "fps": num / den if den else 30.0,
        "audio": tracks,
    }
    cache_file.write_text(json.dumps(data), encoding="utf-8")
    return data


def track_for(probe: dict, role: str) -> dict | None:
    return next((t for t in probe["audio"] if t["role"] == role), None)


def read_audio(path: str | Path, audio_index: int, start: float, duration: float, sr: int = 22050) -> np.ndarray:
    """Decode a mono float32 window of one audio track."""
    cmd = [tools.ffmpeg(), "-v", "error", "-ss", f"{max(start, 0):.3f}", "-t", f"{duration:.3f}",
           "-i", str(path), "-map", f"0:a:{audio_index}", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True, creationflags=tools.CREATE_NO_WINDOW)
    if proc.returncode != 0:
        raise tools.ToolError(proc.stderr.decode(errors="replace")[-400:])
    return np.frombuffer(proc.stdout, dtype=np.float32)
