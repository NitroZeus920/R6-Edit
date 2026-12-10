# Codex audit 01 — V1 effects engine (read-only, code only)

Recorded by Claude from Codex's report, 2026-12-10. Codex read only r6montage/timeline.py,
effects.py, render.py and presets/aggressive_velocity.json; no media or private data.
Codex marked its visual statements as hypotheses inferred from code.

## Root causes
- **Speed ramps are speed steps** (timeline.py:290, effects.py:30): s(t) continuous but s'(t) jumps,
  aggressive goes 1 → 1.9 → 0.3 → 1.25; at 0.3× only ~9 distinct source frames per second.
- **Shake aliases** (effects.py:74): 15 Hz horizontal sits at Nyquist for 30 fps (sin(πn) = 0 on
  frame-aligned events), 19.65 Hz vertical aliases to 10.35 Hz, vertical phase 1.1 rad gives an
  immediate ≈0.62 A displacement: a snap then mechanical wobble.
- **Zoom** (effects.py:49): linear attack then exponential decay → velocity discontinuities; 0.05 s
  attack is 1.5 frames; punches accumulate; constant drift keeps cropping.
- **Crop protection** (effects.py:76, 90–91): static margin from the largest single amplitude, overlapping
  shakes sum; centre clamp flattens motion and adds kinks; permanent overscan costs detail.
- **Motion blur is temporal ghosting** (effects.py:171): fixed 3-frame tmix (~66.7 ms span) before
  retiming, independent of shutter and speed; camera motion gets no blur.
- **Flash washes blacks** (effects.py:102): brightness offset + contrast cut, not exposure gain.
- **Freezes** rely on timestamp gaps; zero-speed entry/exit is abrupt; extra holds appear when footage
  or handles run short (timeline.py:252–299, 313–333).
- **Repetition**: music energy only drives cut pacing, not effect choice or intensity.

## Recommendations
- Deterministic timeline IR; solve s(t) = s0 + ∫v with v ≥ 0 and s(t_beat) = s_kill, constraining the
  integral directly; reject infeasible layouts rather than silently inserting long holds.
- Shutter blur sampling s(t_n + τ) *and the camera transform at each sub-time*; averaging real frames
  cannot recover sub-frame motion, so keep deep slow-mo brief; optical flow only selectively, with
  rejection around muzzle flashes, occlusion and HUD.
- Shake: band-limited noise ~2–5 Hz, eased envelopes, overscan from transformed corners over the whole
  shutter interval, smoothed upper envelope; one resampling pass; protect crosshair/HUD.
- Flash in linear light weighted to highlights with soft roll-off; aberration, directional blur and
  bloom as sparse accents; a director that chooses which effects fire.
- Audio on the same source-time map; V1 echo mode plays slow sections at normal speed and pads
  (effects.py:255), breaking event timing.
- Performance risk: RGB24 = 6.22 MB/frame (~560 MB/s per pipe direction for 3 workers), float32 frames
  24.9 MB; use bounded streaming, pooled buffers, capped OpenCV threads, backpressure, stderr draining;
  benchmark 1/2/3 workers.

## Proposed gates
Curves C1, no reversal; kill frame within 0.5 frame of beat; translation ≤ 4 px/frame, rotation
≤ 0.15°/frame, displacement change ≤ 2 px/frame²; zero invalid coverage on edge test; identity at
zero shutter; audio markers ≤ 10 ms, drift < 5 ms/60 s after mux; ≥ 30 aggregate fps for the
processor, ≥ 15 fps full pipeline, < 6 GB peak memory.
