"""Locate and run external tools (FFmpeg, FFprobe, Node/HyperFrames) and pick an encoder."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from .config import ROOT, load_settings

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class ToolError(RuntimeError):
    pass


def _candidates(name: str) -> list[Path]:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    found = []
    if which := shutil.which(name):
        found.append(Path(which))
    found.append(local / "Microsoft" / "WinGet" / "Links" / f"{name}.exe")
    packages = local / "Microsoft" / "WinGet" / "Packages"
    if packages.is_dir():
        found.extend(sorted(packages.glob(f"Gyan.FFmpeg*/*/bin/{name}.exe"), reverse=True))
    found.append(Path("C:/ffmpeg/bin") / f"{name}.exe")
    return found


@lru_cache(maxsize=None)
def find_tool(name: str) -> Path:
    settings = load_settings()
    configured = settings.get("ffmpeg_path", "auto")
    if configured and configured != "auto":
        path = Path(configured).with_name(f"{name}.exe")
        if path.is_file():
            return path
    for path in _candidates(name):
        if path.is_file():
            return path
    raise ToolError(f"{name} not found. Run install.bat, or set ffmpeg_path in config/settings.json.")


def ffmpeg() -> str:
    return str(find_tool("ffmpeg"))


def ffprobe() -> str:
    return str(find_tool("ffprobe"))


def run(cmd: list[str], *, timeout: float | None = None, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=CREATE_NO_WINDOW,
    )
    if check and proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-12:])
        raise ToolError(f"{Path(cmd[0]).name} failed ({proc.returncode}):\n{tail}")
    return proc


def probe(path: str | Path) -> dict:
    out = run([ffprobe(), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    return json.loads(out.stdout)


@lru_cache(maxsize=None)
def encoders() -> set[str]:
    out = run([ffmpeg(), "-hide_banner", "-encoders"]).stdout
    return {m.group(1) for m in re.finditer(r"^\s*V\S*\s+(\S+)", out, re.M)}


@lru_cache(maxsize=None)
def amf_works(codec: str = "h264_amf") -> bool:
    """A real 1-second test encode: the encoder can be listed yet fail without an AMD driver."""
    if codec not in encoders():
        return False
    proc = run([ffmpeg(), "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30",
                "-t", "1", "-c:v", codec, "-f", "null", "-"], check=False, timeout=60)
    return proc.returncode == 0


def pick_encoder(preference: str = "auto") -> str:
    """Return 'amf' or 'cpu'."""
    if preference == "cpu":
        return "cpu"
    if amf_works():
        return "amf"
    if preference == "amf":
        raise ToolError("AMD AMF encoding was requested but does not work on this PC.")
    return "cpu"


def video_codec_args(kind: str, quality: str) -> list[str]:
    """kind: amf|cpu. quality: intermediate|final|preview."""
    # Final exports are peak-capped: constant-QP has no ceiling, and film grain (random per frame)
    # would otherwise reach 150+ Mbps. 30 Mbps average / 50 Mbps peak is far above YouTube's
    # 1080p recommendation (8-12 Mbps), so clean footage is unaffected.
    if kind == "amf" and quality == "final":
        return ["-c:v", "h264_amf", "-quality", "quality", "-rc", "vbr_peak", "-b:v", "30M", "-maxrate", "50M",
                "-bufsize", "50M", "-pix_fmt", "yuv420p"]
    if kind == "amf":
        qp = {"intermediate": (12, 14), "final": (18, 20), "preview": (26, 28)}[quality]
        return ["-c:v", "h264_amf", "-quality", "quality" if quality != "preview" else "speed",
                "-rc", "cqp", "-qp_i", str(qp[0]), "-qp_p", str(qp[1]), "-qp_b", str(qp[1] + 2),
                "-pix_fmt", "yuv420p"]
    crf, preset = {"intermediate": (12, "veryfast"), "final": (17, "slow"), "preview": (26, "ultrafast")}[quality]
    cap = ["-maxrate", "50M", "-bufsize", "100M"] if quality == "final" else []
    return ["-c:v", "libx264", "-crf", str(crf), "-preset", preset, *cap, "-pix_fmt", "yuv420p"]


def hyperframes_cli() -> Path | None:
    path = ROOT / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs"
    return path if path.is_file() else None


def node() -> str | None:
    return shutil.which("node")


def doctor() -> list[dict]:
    """Dependency report used by the CLI and the web UI."""
    checks = []

    def add(name, ok, detail, required=True):
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "required": required})

    add("Python", sys.version_info >= (3, 11), sys.version.split()[0])
    for mod in ("numpy", "scipy", "librosa", "soundfile"):
        try:
            __import__(mod)
            add(mod, True, "installed")
        except ImportError as exc:
            add(mod, False, f"missing ({exc}); run install.bat")
    for tool in ("ffmpeg", "ffprobe"):
        try:
            path = find_tool(tool)
            ver = run([str(path), "-version"]).stdout.split("\n")[0]
            add(tool, True, f"{ver} ({path})")
        except (ToolError, OSError) as exc:
            add(tool, False, str(exc))
    try:
        add("AMD AMF encoder", amf_works(), "h264_amf works" if amf_works() else "not available, using CPU (libx264)",
            required=False)
    except (ToolError, OSError) as exc:
        add("AMD AMF encoder", False, str(exc), required=False)
    node_path = node()
    add("Node.js", bool(node_path), node_path or "missing: overlays fall back to FFmpeg text", required=False)
    cli = hyperframes_cli()
    add("HyperFrames", bool(cli), str(cli) if cli else "missing: run install.bat (overlays fall back to FFmpeg text)",
        required=False)
    font = load_settings().get("font_file")
    add("Overlay font", Path(font).is_file(), font, required=False)
    return checks
