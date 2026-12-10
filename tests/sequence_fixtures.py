"""Synthetic Medal-like libraries for editing-mode tests (no real footage)."""
from r6montage.library import Kill, Source


def _kill(epoch, label, streak, play, sources, headshot=False, op='Ash', map_='Bank'):
    k = Kill(kill_id=str(epoch), epoch_ms=epoch, label=label, headshot=headshot, operator=op, map=map_,
             mode='Ranked', session_id='s', sources=sources)
    k.streak, k.play_id = streak, play
    return k


# (kill gaps in seconds, operator, map); every play is recorded in one main clip. Play 2's last
# two kills are ALSO in an overlapping second recording, like Medal's back-to-back clips.
PLAYS = [
    ([], 'Ash', 'Bank'),                       # single kill
    ([4.0, 7.5], 'Sledge', 'Villa'),           # 3K, compressible gaps
    ([18.0, 3.0, 40.0], 'Doc', 'Bank'),        # 4K, one long gap (internal cut)
    ([2.0], 'Deimos', 'Villa'),                # double
    ([9.0, 6.0, 12.0, 5.0], 'Ash', 'Clubhouse'),  # Ace
    ([60.0, 10.0], 'Doc', 'Villa'),            # 3K with a very long first gap
    ([], 'Sledge', 'Bank'),
    ([3.5, 14.0], 'Deimos', 'Clubhouse'),      # 3K
]


def sequence_library():
    kills = []
    for p, (gaps, op, mp) in enumerate(PLAYS):
        base_ms = (p + 1) * 3_600_000
        lead = 12.0
        times = [lead]
        for g in gaps:
            times.append(times[-1] + g)
        dur = times[-1] + 10.0
        n = len(times)
        for j, t in enumerate(times):
            streak = j + 1 if n >= 3 or n == 2 else 1
            label = {3: '3K', 4: '4K', 5: 'Ace'}.get(streak, 'Kill') if j == n - 1 or streak >= 3 else 'Kill'
            srcs = [Source(f'p{p}main', f'p{p}main.mp4', t, False, dur)]
            if p == 2 and j >= 2:     # overlapping recording of the same moments
                srcs.append(Source('p2overlap', 'p2overlap.mp4', t - times[1] + 2.0, False, 50.0))
            kills.append(_kill(base_ms + round(t * 1000), label, streak, f'p{p}', srcs,
                               headshot=(p + j) % 2 == 0, op=op, map_=mp))
    return kills
