"""Line Medal's kill bookmarks up with the kill as it happens on screen (Rainbow Six Siege).

Medal's bookmark times are usually exact, but some recordings are shifted as a whole: every kill
in that file is 1-2.5 s early or late (measured 2026-12-10: 106 of 141 detectable kills within
0.1 s; the misses were whole recordings off by +0.9, +1.15, +1.3, +1.8, -2.4 s ...). Early times
cut the shot before the kill; late times show the aftermath.

Siege draws an orange X on the crosshair for 0.2-0.3 s at the instant you kill someone. We look
for it in a small box at the screen centre around each bookmark, then estimate one offset per
recording from all of its kills (a single stray marker cannot move a recording), and finally snap
each kill to the marker nearest its corrected time. Kills without a visible marker keep the
recording's offset (or Medal's time when nothing could be measured).

Local and deterministic: FFmpeg decodes a 72x72 pixel box, OpenCV counts pixels. Results are cached
per recording in cache/killsync/.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import tools
from .config import cache_dir

VERSION = 1
FPS = 30
BOX = 72                    # crosshair box at 1080p, scaled for other heights
WINDOW = (-3.5, 2.5)        # searched around each bookmark (s)
MATCH_S = 0.1               # a marker this close to a predicted time confirms it
SNAP_S = 0.15               # largest per-kill correction once the recording offset is applied
MIN_RUN = 4                 # frames the marker must persist (it lasts 6-9 frames at 30 fps)


def _diag_mask() -> np.ndarray:
    yy, xx = np.mgrid[:BOX, :BOX] - (BOX - 1) / 2
    r = np.hypot(xx, yy)
    return (np.abs(np.abs(xx) - np.abs(yy)) <= 4) & (r <= 24) & (r >= 3)


DIAG = _diag_mask()


def marker_counts(video: str, t0: float, dur: float) -> tuple[np.ndarray, np.ndarray]:
    """Orange pixels near the crosshair per frame: (all, on the X's diagonals)."""
    import cv2
    side = f"ih*{BOX}/1080"
    vf = f"fps={FPS},crop={side}:{side}:(iw-{side})/2:(ih-{side})/2,scale={BOX}:{BOX}"
    cmd = [tools.ffmpeg(), "-v", "error", "-ss", f"{max(t0, 0):.3f}", "-i", video, "-t", f"{dur:.3f}",
           "-vf", vf, "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, creationflags=tools.CREATE_NO_WINDOW).stdout
    frames = np.frombuffer(raw, np.uint8)
    frames = frames[: len(frames) // (BOX * BOX * 3) * BOX * BOX * 3].reshape(-1, BOX, BOX, 3)
    if not len(frames):
        return np.zeros(0, int), np.zeros(0, int)
    hsv = cv2.cvtColor(frames.reshape(-1, BOX, 3), cv2.COLOR_BGR2HSV).reshape(frames.shape)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    orange = (h >= 8) & (h <= 20) & (s > 140) & (v > 200)
    flat = orange.reshape(len(frames), -1)
    return flat.sum(1), (orange & DIAG).reshape(len(frames), -1).sum(1)


def marker_onsets(total: np.ndarray, diag: np.ndarray) -> list[int]:
    """Frames where an X-shaped orange marker appears and stays (muzzle flash and fire are blobs)."""
    ok = (diag >= 18) & (diag >= 0.35 * total)
    bridged = ok.copy()
    bridged[1:-1] |= ok[:-2] & ok[2:]
    onsets, i = [], 0
    while i < len(bridged):
        if bridged[i]:
            j = i
            while j < len(bridged) and bridged[j]:
                j += 1
            if j - i >= MIN_RUN:
                onsets.append(i)
            i = j
        else:
            i += 1
    return onsets


def kill_events(video: str, time_s: float, duration_s: float) -> list[float]:
    """Marker onsets around one bookmark, in seconds relative to it."""
    t0 = max(time_s + WINDOW[0], 0.0)
    t1 = min(time_s + WINDOW[1], duration_s)
    if t1 - t0 < 0.5:
        return []
    total, diag = marker_counts(video, t0, t1 - t0)
    return [round(t0 + i / FPS - time_s, 3) for i in marker_onsets(total, diag)]


def recording_offset(events: list[list[float]]) -> tuple[float, int]:
    """One offset for a whole recording from every kill's markers: (offset s, kills supporting it)."""
    def support(d: float) -> int:
        return sum(any(abs(e - d) <= MATCH_S for e in ev) for ev in events)

    at_zero = support(0.0)
    best, best_n = 0.0, at_zero
    for d in sorted({e for ev in events for e in ev}, key=abs):
        n = support(d)
        if n > best_n:
            best, best_n = d, n
    with_events = sum(bool(ev) for ev in events)
    if best_n <= at_zero or abs(best) <= MATCH_S:
        return 0.0, at_zero
    # A recording-wide shift needs two kills agreeing, or a lone kill with exactly one marker
    # when it is the only kill of the recording that shows any marker at all.
    lone = best_n == 1 and with_events == 1 and sum(len(ev) for ev in events) == 1 and abs(best) <= 2.5
    if best_n >= 2 or lone:
        return round(best, 3), best_n
    return 0.0, at_zero


def correct(times: list[float], events: list[list[float]]) -> tuple[list[float], list[str], float]:
    """Corrected kill times for one recording, how each was found, and the recording offset."""
    offset, _ = recording_offset(events)
    out, how = [], []
    for t, ev in zip(times, events):
        near = [e for e in ev if abs(e - offset) <= SNAP_S]
        if near:
            e = min(near, key=lambda x: abs(x - offset))
            out.append(round(t + e, 3))
            how.append("marker")
        else:
            out.append(round(t + offset, 3))
            how.append("recording" if offset else "medal")
    return out, how, offset


def _signature(clip: dict) -> str:
    p = Path(clip["video_path"])
    st = p.stat()
    blob = [VERSION, str(p), st.st_size, st.st_mtime_ns, [k["time_s"] for k in clip["kills"]]]
    return hashlib.sha1(json.dumps(blob).encode()).hexdigest()[:16]


def _clip_events(clip: dict, folder: Path) -> list[list[float]]:
    cache = folder / f"{clip['clip_id']}.json"
    sig = _signature(clip)
    if cache.is_file():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("sig") == sig:
                return data["events"]
        except (OSError, ValueError):
            pass
    events = [kill_events(clip["video_path"], k["time_s"], clip["duration_s"]) for k in clip["kills"]]
    cache.write_text(json.dumps({"sig": sig, "events": events}), encoding="utf-8")
    return events


def apply(document: dict, settings: dict, log=print, workers: int = 4) -> dict:
    """Correct kill times in place (Medal's own time is kept as time_s_medal). Returns a summary."""
    folder = cache_dir(settings, "killsync")
    clips = [c for c in document["clips"] if c.get("kills") and c.get("video_path")
             and Path(c["video_path"]).is_file() and c.get("duration_s")]
    todo = [c for c in clips if not (folder / f"{c['clip_id']}.json").is_file()]
    if todo:
        log(f"Checking kill timing in {len(todo)} new recording(s) (one-time, cached)")
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        all_events = list(pool.map(lambda c: _clip_events(c, folder), clips))
    summary = {"recordings": len(clips), "shifted": 0, "marker": 0, "recording": 0, "medal": 0, "offsets": []}
    for clip, events in zip(clips, all_events):
        medal_times = [k.get("time_s_medal", k["time_s"]) for k in clip["kills"]]
        fixed, how, offset = correct(medal_times, events)
        for k, t0, t, h in zip(clip["kills"], medal_times, fixed, how):
            k["time_s_medal"] = t0
            k["time_s"] = min(max(t, 0.0), clip["duration_s"])
            k["time_sync"] = h
            if h == "marker":
                k["time_is_approximate"] = False
            summary[h] += 1
        clip["time_offset_s"] = offset
        if offset:
            summary["shifted"] += 1
            summary["offsets"].append(offset)
    return summary
