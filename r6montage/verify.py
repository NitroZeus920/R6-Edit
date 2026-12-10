"""Check Medal kill timestamps against the gameplay itself.

Audio check (all kills, automatic): in the separate game-audio track, the last gunshot
before a kill registers should sit just before Medal's timestamp. For each kill we find the
strongest transient in [-1.0 s, +0.4 s] and compare its loudness with the quiet baseline
earlier in the window. A consistent, small negative offset means the timestamps are right.

Visual check (optional): a contact sheet of frames around a kill, for a person to inspect.
"""

from __future__ import annotations

import statistics
from pathlib import Path

import numpy as np

from . import media, tools
from .library import Kill

SR = 22050
HOP = 128


def _transient_envelope(y: np.ndarray) -> np.ndarray:
    # High-passed energy flux: gunshots are broadband and sharp; footsteps and voice are not.
    hp = np.diff(y, prepend=y[:1])
    frames = len(hp) // HOP
    energy = np.sqrt(np.mean(hp[: frames * HOP].reshape(frames, HOP) ** 2, axis=1) + 1e-12)
    return np.maximum(np.diff(energy, prepend=energy[:1]), 0)


CONTROL_SHIFT = 2.4  # control window = the same 1.4 s window, 2.4 s earlier in the clip


def check_kill(kill: Kill, pre: float = 3.6, post: float = 0.5) -> dict | None:
    src = kill.best
    probe = media.probe_clip(src.video_path)
    track = media.track_for(probe, "game") or media.track_for(probe, "mixed")
    if track is None:
        return None
    start = max(src.time_s - pre, 0.0)
    y = media.read_audio(src.video_path, track["audio_index"], start, pre + post, SR)
    if len(y) < SR // 2:
        return None
    env = _transient_envelope(y)
    times = start + (np.arange(len(env)) * HOP) / SR - src.time_s

    def peak(lo, hi):
        mask = (times >= lo) & (times <= hi)
        if not mask.any():
            return None
        return int(np.argmax(np.where(mask, env, -1)))

    i = peak(-1.0, 0.4)
    if i is None:
        return None
    c = peak(-1.0 - CONTROL_SHIFT, 0.4 - CONTROL_SHIFT)
    baseline = float(np.median(env)) + 1e-9
    return {
        "kill_id": kill.kill_id,
        "approximate": src.approximate,
        "peak_offset_s": round(float(times[i]), 3),
        "peak_to_baseline": round(float(env[i] / baseline), 1),
        "control_offset_s": None if c is None else round(float(times[c]) + CONTROL_SHIFT, 3),
    }


def audio_report(kills: list[Kill], progress=None) -> dict:
    results = []
    for n, kill in enumerate(kills):
        try:
            r = check_kill(kill)
        except (tools.ToolError, OSError, StopIteration):
            r = None
        if r:
            results.append(r)
        if progress:
            progress(n + 1, len(kills))
    exact = [r for r in results if not r["approximate"]]
    offsets = [r["peak_offset_s"] for r in exact]
    controls = [r["control_offset_s"] for r in exact if r["control_offset_s"] is not None]

    def share_near_zero(values, tol=0.15):
        return round(sum(abs(v) <= tol for v in values) / len(values), 3) if values else None

    kill_share, control_share = share_near_zero(offsets), share_near_zero(controls)
    summary = {
        "kills_checked": len(results),
        "exact_timestamps": len(exact),
        "median_peak_offset_s": round(statistics.median(offsets), 3) if offsets else None,
        "share_peak_within_0.15s_of_timestamp": kill_share,
        "share_in_control_window": control_share,
        # Timestamps line up with gunfire/kill sounds if peaks cluster at 0 far more than by chance.
        "verdict": ("timestamps match gameplay audio"
                    if kill_share and control_share is not None and kill_share >= 1.5 * control_share
                    and abs(statistics.median(offsets)) <= 0.3 else "inconclusive: check visually"),
    }
    return {"summary": summary, "results": results}


def contact_sheet(kill: Kill, out_file: Path, before: float = 1.2, after: float = 0.8, fps: int = 5) -> Path:
    """Frames from kill-before to kill+after (left to right, top to bottom) for visual checks."""
    src = kill.best
    start = max(src.time_s - before, 0)
    frames = int((before + after) * fps)
    cols = 5
    rows = -(-frames // cols)
    tools.run([tools.ffmpeg(), "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", src.video_path,
               "-t", f"{before + after:.3f}", "-vf", f"fps={fps},scale=640:-1,tile={cols}x{rows}:padding=4",
               "-frames:v", "1", str(out_file)])
    return out_file
