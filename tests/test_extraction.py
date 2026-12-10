import hashlib
import sqlite3

import export_r6_clips
from r6montage import library, medal


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_extract_only_siege_clips(medal_db):
    doc, errors = export_r6_clips.build_document(medal_db)
    assert errors == []
    assert doc["summary"]["clips"] == 3
    titles = {c["title"] for c in doc["clips"]}
    assert "Fortnite" not in titles


def test_kills_headshots_multikills_and_duplicates(medal_db):
    doc, _ = export_r6_clips.build_document(medal_db)
    s = doc["summary"]
    assert s["kill_events"] == 6           # 3 + 2 + 1, Death is not a kill
    assert s["unique_kills"] == 5          # the 3K is in both c1 and c2
    c1 = next(c for c in doc["clips"] if c["clip_id"] == "c1")
    assert [k["label"] for k in c1["kills"]] == ["Kill", "Kill", "3K"]
    assert [k["headshot"] for k in c1["kills"]] == [True, False, True]
    assert c1["best_multikill"] == 3
    assert c1["kills"][2]["also_in_clips"] == ["c2"]
    assert c1["other_events"][0]["type"] == "Death"


def test_library_dedupes_and_rebuilds_streaks(medal_db):
    doc, _ = export_r6_clips.build_document(medal_db)
    kills = library.build_kills(doc)
    assert len(kills) == 5
    streaks = [k.streak for k in kills]
    assert streaks[:3] == [1, 2, 3]
    shared = next(k for k in kills if k.label == "3K")
    assert {s.clip_id for s in shared.sources} == {"c1", "c2"}
    # Best source keeps the most context around the kill: c1 (14.5 s in) beats c2 (4.5 s in).
    assert shared.best.clip_id == "c1"
    # The 4K continues the same round; the lone kill 8 minutes later starts a new play.
    assert kills[3].streak == 4 and kills[3].play_id == kills[2].play_id
    assert kills[4].streak == 1 and kills[4].play_id != kills[3].play_id


def test_snapshot_reads_wal_without_touching_source(tmp_path, medal_db):
    live = tmp_path / "live.db"
    live.write_bytes(medal_db.read_bytes())
    writer = sqlite3.connect(live)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("INSERT INTO contents (video_path, metadata, local_content_id) "
                   "SELECT video_path, metadata, 'c9' FROM contents WHERE local_content_id='c3'")
    writer.commit()
    wal = live.with_name(live.name + "-wal")
    assert wal.exists() and wal.stat().st_size > 0   # the new row lives only in the WAL
    before = (sha(live), sha(wal))
    settings = {"cache_dir": str(tmp_path / "cache"), "medal_db": str(live)}
    snap = medal.snapshot_database(live, settings)
    assert (sha(live), sha(wal)) == before           # Medal's files were only read
    con = sqlite3.connect(snap)
    ids = {r[0] for r in con.execute("SELECT local_content_id FROM contents")}
    con.close()
    writer.close()
    assert "c9" in ids
    assert not snap.with_name(snap.name + "-wal").exists()
