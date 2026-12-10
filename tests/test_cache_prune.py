import os
import time

from r6montage import render


def _settings(tmp_path):
    return {"cache_dir": str(tmp_path / "cache"), "cache_limit_gb": 0.000003}   # 3 KB


def _file(path, size, age_s):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    t = time.time() - age_s
    os.utime(path, (t, t))
    return path


def test_prune_deletes_least_recently_used_intermediates_down_to_the_limit(tmp_path):
    s = _settings(tmp_path)
    c = tmp_path / "cache"
    old = _file(c / "segments" / "seg_old.mp4", 2000, 7200)
    lab = _file(c / "lab" / "previews" / "after_x.mp4", 2000, 5000)
    new = _file(c / "overlays" / "ov.mov", 1500, 3600)
    keep = [_file(c / sub / "data.json", 5000, 99999) for sub in ("history", "medal", "probe", "music")]
    freed = render.prune_cache(s)
    assert not old.exists() and not lab.exists() and new.exists()       # 5.5 KB -> 1.5 KB
    assert all(f.exists() for f in keep)                                  # never Medal data or history


def test_prune_keeps_files_in_use_even_above_the_limit(tmp_path):
    s = _settings(tmp_path)
    c = tmp_path / "cache"
    recent = [_file(c / "segments" / f"seg_{i}.mp4", 4000, 60) for i in range(3)]
    render.prune_cache(s)
    assert all(f.exists() for f in recent)


def test_reused_segments_count_as_recently_used(tmp_path):
    s = _settings(tmp_path)
    c = tmp_path / "cache"
    reused = _file(c / "segments" / "seg_a.mp4", 2000, 9000)
    other = _file(c / "segments" / "seg_b.mp4", 2000, 8000)
    render.touch(reused)
    render.prune_cache(s, min_age_s=0)
    assert reused.exists() and not other.exists()


def test_clear_cache_removes_every_intermediate_but_not_history(tmp_path):
    s = _settings(tmp_path)
    c = tmp_path / "cache"
    files = [_file(c / "segments" / "a.mp4", 10, 0), _file(c / "lab" / "previews" / "b.mp4", 10, 0),
             _file(c / "audio_preview" / "c.wav", 10, 0)]
    hist = _file(c / "history" / "used_kills.json", 10, 0)
    render.clear_cache(s)
    assert not any(f.exists() for f in files) and hist.exists()
