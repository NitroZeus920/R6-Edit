"""Read Medal's live database safely.

Medal keeps its database open in SQLite WAL mode, so recent clips may live only in the
`-wal` file. We never open Medal's files with SQLite: we copy the database and its WAL
into our cache, check that nothing changed while copying (retrying if it did), then let
SQLite merge the WAL into *our* copy. Medal's files are only ever read.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from .config import ROOT, cache_dir, load_settings

sys.path.insert(0, str(ROOT))
import export_r6_clips  # noqa: E402  (the reusable extractor at the project root)


class MedalError(RuntimeError):
    pass


def find_medal_database(settings: dict | None = None) -> Path:
    settings = settings or load_settings()
    configured = settings.get("medal_db", "auto")
    if configured and configured != "auto":
        path = Path(configured)
        if not path.is_file():
            raise MedalError(f"medal_db in config/settings.json points to a missing file: {path}")
        return path
    folder = Path(os.environ.get("APPDATA", "")) / "Medal"
    candidates = [p for p in folder.glob("medal-*.db") if "guest" not in p.name]
    if not candidates:
        raise MedalError(f"No Medal database found in {folder}. Set medal_db in config/settings.json.")

    def last_write(p: Path) -> float:
        wal = Path(f"{p}-wal")
        return max(p.stat().st_mtime, wal.stat().st_mtime if wal.exists() else 0)

    return max(candidates, key=last_write)


def _signature(paths: list[Path]) -> list:
    sig = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((p.name, st.st_size, st.st_mtime_ns))
        except FileNotFoundError:
            sig.append((p.name, None, None))
    return sig


def source_signature(db: Path) -> str:
    files = [db, Path(f"{db}-wal")]
    return hashlib.sha1(json.dumps(_signature(files)).encode()).hexdigest()[:16]


def snapshot_database(source: Path | None = None, settings: dict | None = None, attempts: int = 6) -> Path:
    """Copy Medal's database (+WAL) and return a self-contained, checkpointed snapshot."""
    settings = settings or load_settings()
    source = Path(source) if source else find_medal_database(settings)
    wal = Path(f"{source}-wal")
    out_dir = cache_dir(settings, "medal")
    snap = out_dir / "snapshot.db"
    last_error = None
    for attempt in range(attempts):
        for leftover in (snap, Path(f"{snap}-wal"), Path(f"{snap}-shm"), Path(f"{snap}-journal")):
            leftover.unlink(missing_ok=True)
        before = _signature([source, wal])
        shutil.copyfile(source, snap)
        if wal.exists() and wal.stat().st_size:
            shutil.copyfile(wal, f"{snap}-wal")
        after = _signature([source, wal])
        if before != after:
            last_error = "Medal wrote to its database during the copy"
            time.sleep(0.4 * (attempt + 1))
            continue
        try:
            con = sqlite3.connect(snap)
            try:
                status = con.execute("PRAGMA quick_check").fetchone()[0]
                if status != "ok":
                    raise sqlite3.DatabaseError(status)
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                con.execute("PRAGMA journal_mode=DELETE")
            finally:
                con.close()
            Path(f"{snap}-wal").unlink(missing_ok=True)
            Path(f"{snap}-shm").unlink(missing_ok=True)
            return snap
        except sqlite3.DatabaseError as exc:
            last_error = f"snapshot check failed: {exc}"
            time.sleep(0.4 * (attempt + 1))
    raise MedalError(f"Could not take a consistent snapshot of {source.name}: {last_error}")


def load_clip_document(settings: dict | None = None, force: bool = False) -> dict:
    """Extract (or reuse cached) clip metadata from the newest Medal database."""
    settings = settings or load_settings()
    source = find_medal_database(settings)
    signature = source_signature(source)
    cache_file = cache_dir(settings, "medal") / "clips.json"
    if not force and cache_file.is_file():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        if cached.get("source_signature") == signature:
            return _sync_kill_times(cached, settings)
    snap = snapshot_database(source, settings)
    try:
        document, errors = export_r6_clips.build_document(snap)
    except export_r6_clips.MedalDBError as exc:
        raise MedalError(str(exc)) from exc
    document["source_database"] = str(source)
    document["source_signature"] = signature
    document["warnings"] = errors
    document["synced_at"] = time.time()
    cache_file.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return _sync_kill_times(document, settings)


def _sync_kill_times(document: dict, settings: dict) -> dict:
    """Move Medal's kill bookmarks onto the on-screen kill (killsync.py); Medal's time stays as time_s_medal."""
    if settings.get("kill_sync", True):
        from . import killsync
        try:
            document["kill_sync"] = killsync.apply(document, settings)
        except (OSError, RuntimeError) as exc:   # never block the library on this
            document.setdefault("warnings", []).append(f"Kill timing check skipped: {exc}")
    return document
