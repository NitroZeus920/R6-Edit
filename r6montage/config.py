"""Paths, settings and presets. Everything is plain JSON so it can be edited by hand."""

from __future__ import annotations

import copy
import json
import re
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
    "cache_limit_gb": 2.0,
    "kill_sync": True,       # correct Medal kill times from the on-screen kill marker (killsync.py)   # rendered intermediates above this are deleted, least recently used first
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
    """Built-in presets first, then custom ones saved from the Effect Lab (user_*.json)."""
    presets = {}
    files = sorted(PRESET_DIR.glob("*.json"), key=lambda f: (f.stem.startswith("user_"), f.stem))
    for file in files:
        if file.stem.startswith("_"):
            continue
        try:
            presets[file.stem] = load_preset(file.stem)
        except (ValueError, FileNotFoundError, json.JSONDecodeError):
            continue   # a broken custom preset must not take the app down
    return dict(sorted(presets.items(), key=lambda item: (item[1].get('featured', 100), item[0])))


def _read_preset(preset_id: str) -> dict:
    if not isinstance(preset_id, str) or not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", preset_id):
        raise FileNotFoundError(f"Unknown preset '{preset_id}'")
    file = PRESET_DIR / f"{preset_id}.json"
    if not file.is_file():
        raise FileNotFoundError(f"Unknown preset '{preset_id}'")
    return json.loads(file.read_text(encoding="utf-8"))


def load_preset(preset_id: str) -> dict:
    """_base.json <- [extended preset <- ...] <- this preset. `"extends": "<id>"` chains presets,
    so a custom preset only stores what it changes."""
    base_file = PRESET_DIR / "_base.json"
    base = json.loads(base_file.read_text(encoding="utf-8")) if base_file.is_file() else {}
    _read_preset(preset_id)               # validates the id (and that it exists) up front
    chain, seen, pid = [], set(), preset_id
    while pid:
        if pid in seen or len(chain) > 8:
            raise ValueError(f"Preset '{preset_id}' has a circular 'extends' chain")
        seen.add(pid)
        data = _read_preset(pid)
        chain.append(data)
        pid = data.get("extends")
    preset = base
    for data in reversed(chain):
        preset = deep_merge(preset, {k: v for k, v in data.items() if k != "extends"})
    speed = preset.get("speed")
    if speed:
        # Slowing down and speeding up are shaped separately; a preset that only gives one easing
        # (older and custom presets) uses it for both.
        for side in ("decel", "accel"):
            speed.setdefault(side + "_s", speed.get("ease_s", 0.22))
            speed.setdefault(side + "_ease", speed.get("ease", "sine"))
    preset["id"] = preset_id
    preset["custom"] = preset_id.startswith("user_")
    preset["extends"] = chain[0].get("extends")
    return preset
