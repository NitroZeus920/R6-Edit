"""Check a rendered montage: streams, size, frame rate, duration, decode errors, loudness, peaks."""

from __future__ import annotations

import re
from pathlib import Path

from . import tools


def true_peak(path: Path) -> float | None:
    """True peak (dBTP, 4x oversampled, ITU BS.1770) of the first audio stream."""
    proc = tools.run([tools.ffmpeg(), "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
                      "-af", "ebur128=peak=true", "-f", "null", "-"], check=False)
    m_p = re.findall(r"Peak:\s+(-?[\d.]+|-inf) dBFS", proc.stderr)
    return float(m_p[-1]) if m_p and m_p[-1] != "-inf" else None


def validate(path: Path, *, width: int, height: int, fps: int, duration: float, true_peak_max: float = -0.5,
             full_decode: bool = True) -> dict:
    problems, info = [], {}
    if not path.is_file() or path.stat().st_size < 10_000:
        return {"ok": False, "problems": ["output file is missing or empty"], "info": {}}
    data = tools.probe(path)
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    dur = float(data["format"]["duration"])
    info.update({"size_mb": round(path.stat().st_size / 1e6, 1), "duration": round(dur, 3)})
    if not v:
        problems.append("no video stream")
    else:
        num, den = (int(x) for x in v["avg_frame_rate"].split("/"))
        real_fps = num / den if den else 0
        info.update({"video_codec": v["codec_name"], "width": v["width"], "height": v["height"],
                     "fps": round(real_fps, 3), "pix_fmt": v.get("pix_fmt")})
        if (v["width"], v["height"]) != (width, height):
            problems.append(f"resolution {v['width']}x{v['height']} != {width}x{height}")
        if abs(real_fps - fps) > 0.01:
            problems.append(f"frame rate {real_fps:.3f} != {fps}")
    if not a:
        problems.append("no audio stream")
    else:
        info.update({"audio_codec": a["codec_name"], "sample_rate": int(a["sample_rate"]), "channels": a["channels"]})
    if abs(dur - duration) > max(2.0 / fps, 0.1):
        problems.append(f"duration {dur:.3f}s != planned {duration:.3f}s")
    if a:
        proc = tools.run([tools.ffmpeg(), "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
                          "-af", "ebur128=peak=true", "-f", "null", "-"], check=False)
        txt = proc.stderr
        m_i = re.findall(r"I:\s+(-?[\d.]+) LUFS", txt)
        m_p = re.findall(r"Peak:\s+(-?[\d.]+|-inf) dBFS", txt)
        if m_i:
            info["lufs"] = float(m_i[-1])
        if m_p and m_p[-1] != "-inf":
            info["true_peak_db"] = float(m_p[-1])
            if info["true_peak_db"] > true_peak_max:
                problems.append(f"audio true peak {info['true_peak_db']} dBTP is above {true_peak_max}")
    if full_decode and v:
        proc = tools.run([tools.ffmpeg(), "-hide_banner", "-v", "error", "-i", str(path), "-map", "0:v:0",
                          "-f", "null", "-"], check=False)
        errors = [ln for ln in proc.stderr.splitlines() if ln.strip()]
        info["decode_errors"] = len(errors)
        if proc.returncode != 0 or errors:
            problems.append(f"decode errors: {errors[:3]}")
    return {"ok": not problems, "problems": problems, "info": info}
