"""Remember which kills went into finished montages, so the next one uses different footage."""

from __future__ import annotations

import json
import time
from pathlib import Path

from .config import cache_dir, load_settings


def _file(settings: dict | None = None) -> Path:
    return cache_dir(settings or load_settings(), "history") / "used_kills.json"


def load(settings: dict | None = None) -> list[dict]:
    path = _file(settings)
    if not path.is_file():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []


def recent_kill_ids(recent_montages: int, settings: dict | None = None) -> dict[str, int]:
    """kill_id -> how many of the last N montages used it."""
    counts: dict[str, int] = {}
    for entry in load(settings)[-recent_montages:] if recent_montages > 0 else []:
        for kill_id in entry["kill_ids"]:
            counts[kill_id] = counts.get(kill_id, 0) + 1
    return counts


def record(output: str, kill_ids: list[str], settings: dict | None = None) -> None:
    entries = load(settings)
    entries.append({"output": output, "time": time.time(), "kill_ids": sorted(set(kill_ids))})
    _file(settings).write_text(json.dumps(entries, indent=1), encoding="utf-8")


def clear(settings: dict | None = None) -> None:
    _file(settings).unlink(missing_ok=True)
