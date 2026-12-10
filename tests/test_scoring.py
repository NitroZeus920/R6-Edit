from r6montage import selection
from r6montage.config import load_preset
from r6montage.library import Kill, Source


def kill(epoch, streak, headshot=False, op="Ash", map_="Bank", clip="c", t=10.0, dur=60.0, play="p1", label=None):
    k = Kill(kill_id=str(epoch), epoch_ms=epoch, label=label or {3: "3K", 4: "4K", 5: "Ace"}.get(streak, "Kill"),
             headshot=headshot, operator=op, map=map_, mode="Ranked", session_id="s",
             sources=[Source(clip, f"{clip}.mp4", t, False, dur)])
    k.streak, k.play_id = streak, play
    return k


CFG = load_preset("aggressive_velocity")["scoring"]


def score_of(kills):
    shot = selection._make_shot(kills, {kills[0].sources[0].clip_id})
    return selection.score_shot(shot, CFG)


def test_multikills_outrank_single_kills():
    single = score_of([kill(1000, 1)])
    three = score_of([kill(1000, 3)])
    four = score_of([kill(1000, 4)])
    ace = score_of([kill(1000, 5)])
    assert ace > four > three > single


def test_headshot_and_fast_follow_up_bonus():
    assert score_of([kill(1000, 1, headshot=True)]) > score_of([kill(1000, 1)])
    fast = score_of([kill(1000, 1, t=10), kill(1800, 2, t=10.8)])
    slow = score_of([kill(1000, 1, t=10), kill(3900, 2, t=12.9)])
    assert fast > slow


def test_recently_used_penalty():
    shot = selection._make_shot([kill(1000, 3)], {"c"})
    fresh = selection.score_shot(shot, CFG)
    used = selection.score_shot(shot, CFG, {"1000": 1})
    assert used < fresh


def test_clusters_close_kills_into_one_shot():
    ks = [kill(10_000, 1, t=10), kill(11_000, 2, t=11), kill(30_000, 3, t=30)]
    shots = selection.build_shots(ks, cluster_gap_s=3.0)
    assert [len(s.kills) for s in shots] == [2, 1]


def test_filters():
    ks = [kill(1000, 1, op="Ash", play="a"), kill(2000, 3, op="Doc", map_="Villa", play="b")]
    assert [k.kill_id for k in selection.filter_kills(ks, min_kills=3)] == ["2000"]
    assert [k.kill_id for k in selection.filter_kills(ks, operators=["ash"])] == ["1000"]
    assert [k.kill_id for k in selection.filter_kills(ks, maps=["Villa"])] == ["2000"]
    assert selection.filter_kills(ks, date_from="2100-01-01") == []


def test_selection_covers_duration_without_repeats_or_overlap():
    preset = load_preset("aggressive_velocity")
    ks = []
    for i in range(30):
        ks.append(kill(1_000_000 * (i + 1), 1 + i % 3, headshot=i % 2 == 0, op=["Ash", "Doc", "Sledge"][i % 3],
                       clip=f"c{i}", play=f"p{i}"))
    groups = selection.select_groups(ks, preset, target_s=30)
    ids = [k for g in groups for k in g.kill_ids]
    assert len(ids) == len(set(ids))
    total = sum(selection.estimate_shot_seconds(s, preset) for g in groups for s in g.shots)
    assert total >= 30
    # Overlapping real-time windows are never both chosen.
    a = kill(5_000_000_000, 3, clip="x1", play="q1")
    b = kill(5_000_000_500, 3, clip="x2", play="q2")
    picked = selection.select_groups([a, b], preset, target_s=60)
    assert len(picked) == 1


def test_avoid_used_prefers_fresh_kills():
    preset = load_preset("clean_competitive")
    ks = [kill(1_000_000 * (i + 1), 3, clip=f"c{i}", play=f"p{i}") for i in range(20)]
    used = {k.kill_id: 1 for k in ks[:5]}
    groups = selection.select_groups(ks, preset, target_s=20, used=used, avoid_used=True)
    chosen = {k for g in groups for k in g.kill_ids}
    assert not chosen & set(used)
