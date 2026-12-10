# Editing modes: Smart Sequence (default) and Dynamic Montage

Status: implemented 2026-12-10.

## Why

Dynamic Montage (the original editor, `selection.select_groups`) only keeps a round together as
a "story" from 4K upwards (`story_min_streak: 4`), and even then each kill is its own shot. A 3K
(most rounds in the library) becomes three separate highlights mixed with other rounds, and
overlapping Medal recordings can make the picture switch recordings between kills.

Library facts (2026-12-10): 166 kills, 56 rounds, 50 of them 3K or better. Every one of those
rounds has at least one recording that contains all of its kills. Gaps between kills are often
20–100 s, so a round cannot simply be played through.

## Modes

| | Dynamic Montage | Smart Sequence (default) |
|---|---|---|
| Unit | one kill (or a tight cluster) | one round: every kill, in order |
| Source | best recording per kill | one recording for the whole sequence |
| Between kills | cuts, other rounds may follow | sped-up downtime or a clean internal cut |
| Code | `selection.select_groups` + `timeline._Layout.place` | `sequence.select_sequences` + `_Layout.place_sequence` |

The mode is a render option (`editing_mode`, `sequence` settings), not part of a visual preset:
every preset works in both modes. The CLI takes `--editing smart|dynamic`, `--max-speed`,
`--max-gap` and `--no-internal-cuts`. `kill_ids` restricts planning to the chosen kills' whole rounds
(groundwork for a custom selection screen, used by the comparison renders).

## Grouping (`sequence.build_sequences`)

Kills belong together when Medal's metadata puts them in the same round (`library._assign_plays`:
session, time, deaths, and the 3K/4K/Ace labels) and consecutive kills are at most `max_gap_s`
apart. The sequence's recording is the one that contains every kill with the most context and
exact timestamps. If no single recording holds the whole run, it is split where coverage ends.
Overlapping recordings never duplicate a kill: kills are de-duplicated by time in
`library.build_kills`, and each kill belongs to exactly one sequence.

## Layout (`timeline._Layout.place_sequence`)

```
lead-in ─ KILL ─ follow ─ »» downtime up to max_speed »» ─ 1x lead ─ KILL ─ … ─ preset ramp ─ FINAL KILL (impact)
```

- Every kill plays at 1x (`kill_pre_s` before, `kill_post_s` after); the final kill of the
  sequence keeps the visual preset's impact (ramp, slow motion, freeze, post-roll).
- Each kill is placed on a beat when its downtime can be sped up anywhere from 1x to `max_speed`
  to reach one. When kills are too close to move independently, the lead-in of the first kill is
  searched frame by frame so the final kill (and as many others as possible) land on beats.
- Downtime that would still last more than `cut_after_s` (2.5 s) at `max_speed` becomes a clean
  hard cut inside the same recording (`allow_internal_cuts`); the next part starts with a lead-in.
- The best sequence is started when a simulated placement shows its final kill can reach the drop.
- The time map eases every speed change (≥ 0.35 s); the anchor kill is pinned exactly.
- Game audio follows the picture (gunshots in sync) and is turned down to −10 dB at 3x and faster
  so sped-up downtime never sounds like chipmunks. Discord and mic stay at 1x (`voice.py`).

## Never dropping kills

A chosen sequence is never shortened (`preserve_full_sequences`). Near the end of the song the
editor prefers a sequence that fits; if one still does not fit, the music window is extended when
the song has music left ("Montage extended by …"), otherwise the whole sequence is left out with a
warning. Sequences far longer than the requested duration are not selected while shorter ones exist.
With `preserve_full_sequences` off, earlier parts may be dropped to reach the drop, always with a
warning that says how many kills were left out.

## Settings (`sequence.DEFAULTS`)

| key | default | UI |
|---|---|---|
| `max_speed` | 4.0 | Max downtime speed (1–8×) |
| `max_gap_s` | 120 | Max gap between related kills |
| `allow_internal_cuts` | true | Allow clean internal cuts on long waits |
| `prioritize_multikills` | true | +25 % score for a complete 3K/4K/Ace |
| `preserve_full_sequences` | true | Preserve full sequences |
| `cut_after_s`, `kill_pre_s`, `kill_post_s`, `multikill_bonus` | 2.5, 0.9, 0.5, 0.25 | API / CLI only |

## Verification

- `tests/test_editing_modes.py`: 36 fingerprints of Dynamic Montage timelines (9 presets × 2
  libraries × 2 seeds) recorded before this change; the same fingerprints generated from commit
  503f0ed in a separate worktree are identical. Smart Sequence: rounds whole, chronological, one
  recording, nothing inserted inside a sequence, internal cuts are hard cuts, kills at 1x and back
  to 1x before them, downtime sped up and never above `max_speed`, final kills on beats, the best
  sequence on the drop, never trimmed on a short song, deterministic, no duplicate or overlapping
  moments, option validation, independence from presets.
- `tests/test_web_render.cjs`: the mode and settings reach the render request; Smart is the default.
- Real footage (an Ace, a 4K and two 3Ks, "This Feeling (Sped Up)", Clean Velocity, 1080p):
  Dynamic showed 9 of 15 kills in 18.4 s; Smart showed all 15 in 37.6 s, every round whole from
  one recording (in-game clock always running forward within a round), downtime up to 3.9×.
  All 15 kills are within half a frame of a beat after time-map smoothing; at the 11 kills that
  play at 1x the original game audio sits within 1 ms of the picture (cross-correlation 0.87–1.0).
