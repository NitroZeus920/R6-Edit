# Kill timing: matching Medal's bookmarks to the footage

Status: implemented 2026-12-10 (`r6montage/killsync.py`, `medal._sync_kill_times`).

## Problem

Users saw shots that cut before the kill, cut away right after it, or showed nothing happening.
Measured on the library (166 kills, 67 recordings): Medal's bookmark is within 0.1 s of the
on-screen kill for most kills, but 16 recordings are shifted as a whole, every kill in them by the
same amount (+0.37 to +2.13 s late on screen, one -0.47 s). Early bookmarks make the cut land before
the kill; late ones show the aftermath. Separately, some presets cut away 0.43 s after a kill.

## Fix

1. **Kill marker.** Siege draws an orange X on the crosshair for 0.2-0.3 s at the instant of a
   kill. For every bookmark, FFmpeg decodes a 72x72 box at the screen centre for -3.5..+2.5 s at
   30 fps; OpenCV counts saturated orange pixels, and how many lie on the X's diagonals. An onset is
   4+ frames where at least 18 pixels and 35 % of the orange lie on the diagonals (muzzle flash,
   fire and explosions are blobs and fail that test).
2. **One offset per recording.** The offset most kills agree on (within 0.1 s) wins if it beats
   "no shift"; it needs two kills, or a recording whose only kill shows exactly one marker.
3. **Per kill.** The marker within 0.15 s of the shifted bookmark is used (`time_sync: marker`);
   otherwise the recording offset (`recording`) or Medal's own time (`medal`).
4. Medal's time is kept as `time_s_medal`. Results are cached per recording in
   `cache/killsync/` (one-time ~1 min for 67 recordings, then 0.1 s). `kill_sync: false` in
   `config/settings.json` turns it off.
5. **Hold after the kill.** `pacing.min_after_kill_s` (0.75 s, `_base.json`) is the shortest time a
   shot stays after its kill; only the last shot before the song ends may be shorter. This changed
   Dynamic Montage output for Clean Velocity, Competitive Highlights and Impact Phonk (golden
   fingerprints regenerated); the other presets already held longer.

## Results (2026-12-10)

- Library: 145 kills confirmed by a marker, 7 moved with their recording, 27 unmeasured (no
  marker visible, e.g. round-ending kills hidden by the banner).
- Spot checks of corrected kills (+2.13, +1.83, +0.9, -0.47 s): the X marker and score pop-up
  appear exactly at the corrected time; at Medal's time the enemy was still alive.
- Six real montages (Dynamic and Smart × Impact Phonk, Clean Velocity, Cinematic, 60 s): kills
  whose real moment was not fully on screen went from 12 to 0.
- Shortest hold after a kill across all presets and both modes: 0.43 s before, 0.83 s after.

## Limits

Rainbow Six Siege only (the marker is game-specific; a future game adapter needs its own detector).
A recording whose kills all lack a marker cannot be corrected. A custom orange reticle colour could
confuse the detector; the two-kill agreement rule limits the damage to single stray kills.
