import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))


def clip_metadata(uuid, title, process, bookmarks, duration=60.0, op="Ash", map_="Bank", session="s1"):
    return {
        "uuid": uuid, "title": title, "clipDuration": duration, "width": 1920, "height": 1080, "frameRate": 30.0,
        "audioStreams": [{"index": 1, "title": "All Audio"}, {"index": 2, "title": "RainbowSix"},
                         {"index": 5, "title": "Microphone"}],
        "recorder": {"processName": process, "tags": {"Map": map_, "Operator": op, "Mode": "Ranked"}},
        "gameState": {"sessionId": session}, "tags": ["ranked"], "bookmarks": bookmarks,
    }


def bm(name, time_s, epoch_ms, headshot=False):
    data = {"Event ID": "x", "mapName": "Bank"}
    if headshot:
        data["headshot"] = "true"
    return {"name": name, "time": time_s, "timestamp": epoch_ms, "data": data, "priority": 400}


@pytest.fixture
def medal_db(tmp_path):
    """A small Medal-shaped database with JSONB metadata, overlapping clips and a non-Siege clip."""
    videos = tmp_path / "videos"
    videos.mkdir()
    rows = []
    base = 1_790_000_000_000
    clips = [
        ("c1", "3K", "RainbowSix", [bm("Kill", 10.0, base + 10_000, True), bm("Kill", 12.0, base + 12_000),
                                    bm("3K", 14.5, base + 14_500, True), bm("Death", 40.0, base + 40_000)]),
        # Overlaps c1: the 3K is recorded again (same wall-clock time) plus one more kill.
        ("c2", "4K", "RainbowSix", [bm("3K", 4.5, base + 14_500, True), bm("4K", 30.0, base + 40_000 - 10_000)]),
        ("c3", "Kill", "RainbowSix", [bm("Kill", 9.0, base + 500_000)]),
        ("c4", "Fortnite", "FortniteClient-Win64-Shipping", [bm("Kill", 5.0, base + 900_000)]),
    ]
    for uid, title, proc, marks in clips:
        video = videos / f"{uid}.mp4"
        video.write_bytes(b"\0" * 16)
        meta = clip_metadata(uid, title, proc, marks)
        rows.append((uid, str(video), json.dumps(meta)))
    db = tmp_path / "medal-test.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE contents (created_at INTEGER, category_id TEXT, video_path TEXT, image_path TEXT,"
                " thumbnail_path TEXT, metadata BLOB, remote_content_id TEXT, local_content_id TEXT,"
                " parent_id TEXT, film_reel_path TEXT, storyboard_path TEXT)")
    for uid, video, meta in rows:
        con.execute("INSERT INTO contents (video_path, metadata, local_content_id) VALUES (?, jsonb(?), ?)",
                    (video, meta, uid))
    con.commit()
    con.close()
    return db


def synthetic_analysis(bpm=120.0, duration=90.0, drop=32.0):
    period = 60 / bpm
    beats = [round(i * period, 4) for i in range(int(duration / period))]
    step = 0.25
    curve = [0.3 if t < drop else 0.9 for t in [i * step for i in range(int(duration / step))]]
    return {"path": "song.wav", "name": "song.wav", "duration": duration, "bpm": bpm, "beats": beats,
            "downbeats": beats[::4], "drops": [{"time": drop, "strength": 0.5}], "beat_energy": [],
            "energy_curve": curve, "energy_curve_step": step}
