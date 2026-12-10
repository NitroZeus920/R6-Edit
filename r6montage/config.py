"""Paths, settings and presets. Everything is plain JSON so it can be edited by hand."""

from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
PRESET_DIR = ROOT / "presets"
WEB_DIR = ROOT / "web"
SETTINGS_FILE = CONFIG_DIR / "settings.json"

DEFAULT_SETTINGS = {
    "medal_db": "auto",
    "music_dir": "music",
    "output_dir": "output",
    "cache_dir": "cache",
    "encoder": "auto",
    "ffmpeg_path": "auto",
    "server_host": "127.0.0.1",
    "server_port": 8765,
    "parallel_segments": 3,
    "kill_time_offset_s": 0.0,
    "history_recent_montages": 3,
    "font_file": "C:/Windows/Fonts/arialbd.ttf",
}


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_settings() -> dict:
    settings = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.is_file():
        settings.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    return settings


def resolve_dir(settings: dict, key: str) -> Path:
    path = Path(settings[key])
    if not path.is_absolute():
        path = ROOT / path
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir(settings: dict, *parts: str) -> Path:
    path = resolve_dir(settings, "cache_dir").joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def list_presets() -> dict[str, dict]:
    presets = {}
    for file in sorted(PRESET_DIR.glob("*.json")):
        if file.stem.startswith("_"):
            continue
        presets[file.stem] = load_preset(file.stem)
    return presets


def load_preset(preset_id: str) -> dict:
    base_file = PRESET_DIR / "_base.json"
    base = json.loads(base_file.read_text(encoding="utf-8")) if base_file.is_file() else {}
    file = PRESET_DIR / f"{preset_id}.json"
    if not file.is_file():
        raise FileNotFoundError(f"Unknown preset '{preset_id}'")
    preset = deep_merge(base, json.loads(file.read_text(encoding="utf-8")))
    preset["id"] = preset_id
    return preset
