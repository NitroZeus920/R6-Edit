"""Export Rainbow Six Siege clip and kill metadata from a copied Medal.tv database.

Usage:
    python export_r6_clips.py medal-818866525.db -o r6_clips.json
    python export_r6_clips.py medal-818866525.db -o r6_triples.json --min-kills 3
    python export_r6_clips.py --live -o r6_clips.json   # newest live Medal db, via a WAL-safe snapshot

The database is opened read-only. Only the `contents` table is queried, and only
the fields listed below are exported: no credentials, account ids, share URLs or
other players' names. Standard library only; needs SQLite 3.45+ (Python 3.13+
on Windows, or Blender's bundled Python).
"""

import argparse
import json
import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

GAME_PROCESS = "RainbowSix"

# Medal stores one bookmark per kill. From the third kill of a streak onward the
# bookmark is named after the streak size instead of "Kill".
KILL_LABELS = {"Kill": None, "3K": 3, "4K": 4, "Ace": 5}


class MedalDBError(RuntimeError):
    pass


def open_read_only(db_path: Path) -> sqlite3.Connection:
    if sqlite3.sqlite_version_info < (3, 45, 0):
        raise MedalDBError(f"SQLite 3.45+ is required to read Medal's metadata; this Python has {sqlite3.sqlite_version}.")
    if not db_path.is_file():
        raise MedalDBError(f"Database not found: {db_path}")
    wal = Path(f"{db_path}-wal")
    if wal.exists() and wal.stat().st_size:
        raise MedalDBError(f"{wal.name} exists, so this looks like a live database. Use --live, which reads a safe snapshot.")
    # immutable=1 stops SQLite from creating -wal/-shm files next to the database.
    return sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def iso_utc(epoch_ms: int) -> str:
    return datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")


def build_clip(content_id: str, video_path: str | None, metadata: dict) -> dict:
    recorder = metadata.get("recorder") or {}
    tags = recorder.get("tags") or {}
    kills, other_events = [], []

    for mark in sorted(metadata.get("bookmarks") or [], key=lambda b: b["timestamp"]):
        event = {
            "time_s": mark["time"],
            # Medal sometimes stores whole seconds only; those are roughly +/-1 s.
            "time_is_approximate": isinstance(mark["time"], int),
            "epoch_ms": mark["timestamp"],
        }
        if mark["name"] in KILL_LABELS:
            kills.append({
                **event,
                "label": mark["name"],
                "multikill": KILL_LABELS[mark["name"]],
                # Medal writes headshot="true" or omits the key altogether.
                "headshot": (mark.get("data") or {}).get("headshot") == "true",
            })
        else:
            other_events.append({"type": mark["name"], **event})

    path = Path(video_path) if video_path else None
    return {
        "clip_id": metadata.get("uuid") or content_id,
        "title": metadata.get("title"),
        "video_path": str(path) if path else None,
        "video_exists": bool(path and path.is_file()),
        "duration_s": metadata.get("clipDuration"),
        "width": metadata.get("width"),
        "height": metadata.get("height"),
        "fps": metadata.get("frameRate"),
        "audio_tracks": [
            {"stream_index": a.get("index"), "title": a.get("title")}
            for a in metadata.get("audioStreams") or []
        ],
        "map": tags.get("Map"),
        "operator": tags.get("Operator"),
        "mode": tags.get("Mode"),
        "medal_tags": metadata.get("tags") or [],
        "session_id": (metadata.get("gameState") or {}).get("sessionId"),
        "kill_count": len(kills),
        "headshot_count": sum(k["headshot"] for k in kills),
        "best_multikill": max((k["multikill"] for k in kills if k["multikill"]), default=None),
        "kills": kills,
        "other_events": other_events,
    }


def mark_duplicates(clips: list[dict]) -> None:
    """Overlapping saves can contain the same kill; link them by wall-clock time."""
    seen = defaultdict(set)
    for clip in clips:
        for kill in clip["kills"]:
            seen[kill["epoch_ms"]].add(clip["clip_id"])
    for clip in clips:
        for kill in clip["kills"]:
            kill["also_in_clips"] = sorted(seen[kill["epoch_ms"]] - {clip["clip_id"]})


def extract(db_path: Path) -> tuple[list[dict], list[str]]:
    connection = open_read_only(db_path)
    clips, errors = [], []
    try:
        rows = connection.execute("SELECT local_content_id, video_path, json(metadata) FROM contents")
        for content_id, video_path, raw in rows:
            try:
                metadata = json.loads(raw)
                if (metadata.get("recorder") or {}).get("processName") != GAME_PROCESS:
                    continue
                clips.append(build_clip(content_id, video_path, metadata))
            except (TypeError, ValueError, KeyError, AttributeError) as error:
                errors.append(f"{content_id}: {type(error).__name__}: {error}")
    finally:
        connection.close()
    clips.sort(key=lambda c: min((k["epoch_ms"] for k in c["kills"]), default=0))
    return clips, errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("database", type=Path, nargs="?", help="copied Medal .db file")
    parser.add_argument("--live", action="store_true",
                        help="read Medal's own database through a WAL-safe snapshot instead of a copied file")
    parser.add_argument("-o", "--output", type=Path, default=Path("r6_clips.json"))
    parser.add_argument("--min-kills", type=int, default=0, help="only export clips whose kill count or multikill reaches this")
    args = parser.parse_args()

    if args.live:
        from r6montage.medal import snapshot_database
        args.database = snapshot_database()
    if not args.database:
        parser.error("give a database file or --live")
    if args.output.resolve() == args.database.resolve():
        sys.exit("Refusing to overwrite the database.")

    try:
        document, errors = build_document(args.database, args.min_kills)
    except MedalDBError as error:
        sys.exit(str(error))
    args.output.write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps(document["summary"], indent=2))
    for message in errors:
        print("warning:", message, file=sys.stderr)


def build_document(db_path: Path, min_kills: int = 0) -> tuple[dict, list[str]]:
    clips, errors = extract(db_path)
    # A trimmed clip can hold only the "3K" bookmark, so check the multikill too.
    clips = [c for c in clips if max(c["kill_count"], c["best_multikill"] or 0) >= min_kills]
    mark_duplicates(clips)
    for clip in clips:
        for event in (*clip["kills"], *clip["other_events"]):
            event["utc"] = iso_utc(event["epoch_ms"])

    unique_kills = {k["epoch_ms"]: k for c in clips for k in c["kills"]}
    summary = {
        "clips": len(clips),
        "clips_with_kills": sum(1 for c in clips if c["kill_count"]),
        "kill_events": sum(c["kill_count"] for c in clips),
        "unique_kills": len(unique_kills),
        "unique_headshots": sum(k["headshot"] for k in unique_kills.values()),
        "unique_aces": sum(k["label"] == "Ace" for k in unique_kills.values()),
        "missing_videos": sum(not c["video_exists"] for c in clips),
        "unreadable_rows": len(errors),
    }
    document = {
        "schema_version": 1,
        "source_database": db_path.name,
        "time_reference": "time_s is seconds from the start of that clip's video file",
        "summary": summary,
        "clips": clips,
    }
    return document, errors


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
