# Effects Engine V2 — design record

Lead: Claude. Independent reviewer: Codex (via the Codex plugin, code-only access: no Medal
database, clip metadata, cache, music or video was shared with it).

## 1. Why V1 effects look cheap (Claude's analysis, confirmed independently by Codex)

| Effect | V1 implementation | Root cause |
| --- | --- | --- |
| Speed ramp | constant-speed pieces, `setpts` piecewise-linear (`timeline.solve_pieces`, `effects.retime_expr`) | speed *steps* (1 → 1.9 → 0.3 → 1.25 in one frame); 0.3× slow-mo shows each 30 fps frame 3–4 times |
| Shake | decaying sines at 11–15 Hz | 15 Hz = Nyquist at 30 fps (horizontal motion vanishes on frame-aligned events), 19.6 Hz aliases to 10.4 Hz, vertical phase offset snaps the image by ~0.6 A on the first frame; reads as jitter, not camera impact |
| Zoom punch | linear 1.5-frame attack, exponential release, plus static overscan and constant drift | velocity discontinuities, permanent crop of HUD even between kills |
| Motion blur | fixed 3-frame `tmix` before retiming | ghost copies 33 ms apart, independent of speed or shutter; camera motion never blurred |
| Flash | `eq` brightness offset + contrast cut | lifts blacks to grey (milky wash) instead of over-exposing |
| Freeze | gap in timestamps filled by `fps` | dead stop with abrupt in/out, nothing moves |
| All | every enabled effect on every kill, intensity only from streak | monotone; music energy not used |

## 2. V2 architecture (agreed, with Codex's amendments)

- **Curve planner + Python/OpenCV frame processor.** FFmpeg decodes the source range to a raw pipe,
  Python renders each output frame from per-frame curves, FFmpeg applies geometry/grade/letterbox
  (kept from V1) and encodes with AMF. Same code path for Effect Lab previews and final renders.
  - *Codex challenged* that FFmpeg expressions are not inherently cheap-looking. Agreed in principle,
    but noise-based shake, corner-based overscan and shutter sampling *through* the camera transform
    are impractical as per-pixel expressions; measured cost of the Python path is acceptable (§4).
- **Time map.** Continuous source time s(t) with eased speed transitions (symmetric in-out easing
  preserves area). The integral is constrained directly: a smooth correction bump in the pre-impact
  normal-speed region (not a rescale, which would leave a speed kink at the impact) makes
  s(t_beat) = t_kill exactly. Freezes are explicit holds (speed eased to 0, then back).
- **Shutter motion blur.** Each output frame integrates the source over its shutter interval
  (configurable angle), *including the camera transform at sub-frame times*, so fast ramps, zoom
  punches and shake get physically consistent directional/zoom blur from real frames only.
  Deep slow-mo stays brief; frame blending or optical-flow interpolation is an explicit, labelled
  slow-mo mode, never claimed as real frames.
- **Camera.** One affine resample per (sub)frame: zoom (eased punch / damped spring), rotation
  (small), translation shake from band-limited noise at 2–6 Hz with eased envelopes. Overscan is
  computed from the transformed corners each frame and smoothed with an upper envelope so no
  border ever shows and there is no zoom pumping. Crosshair stays at screen centre.
- **Light.** Exposure flash = linear-light gain with filmic roll-off via per-frame LUT (blacks stay
  black). Highlight bloom and chromatic aberration as sparse impact accents.
- **Director.** Per kill: tier from streak, headshot, anchor, music energy at the impact, drop,
  spacing to neighbouring kills. Each effect has activation rules (min tier, energy, cooldown) and
  intensity scaling, so a lone kill gets a light touch and an ace on the drop gets the full
  coordinated hit.
- **Audio.** Game audio is resampled with the same s(t) (varispeed, exact sync); freezes get an
  explicit tail/silence policy; music stays on the output clock.

## 3. Acceptance gates (from Codex's proposal; measured in tests/benchmarks)

| Area | Gate |
| --- | --- |
| Curves | s, v continuous; boundary speed mismatch < 1e-3×; no reversal |
| Impact | kill frame within 0.5 output frame of the beat, after handles |
| Camera | default translation ≤ 4 px/frame outside impact kicks, rotation ≤ 0.15°/frame; no snaps (jerk-bounded) |
| Borders | zero uncovered pixels on bright synthetic edge test |
| Neutral | all effects at zero intensity → output identical to the source frame (identity) |
| Audio | marker error ≤ 10 ms; drift < 5 ms over 60 s |
| Throughput | report 1/2/3-worker fps and peak memory; full pipeline ≥ 15 fps at 1080p30, memory < 6 GB |

See `docs/codex/01_effects_audit.md` for Codex's full audit.

## 4. Implementation status and measurements

Measured on the real ace clip (4K source, 1080p output), same kill/window for V1 and V2
(`tools/effect_samples.py --tag baseline|v2`, frames 100–200 around the impact):

| Variant | V1 duplicated frames | V2 | V1 discontinuities ("pops") | V2 | V1 max luma jump | V2 |
| --- | --- | --- | --- | --- | --- | --- |
| speed ramp | 40 | 0 | 17 | 0 | 32.0 | 31.5 |
| all effects | 18 | 0 | 13 | 1 (the impact) | 121.0 (grey flash wash) | 40.9 |

A scene change in the untouched footage gives a luma jump of ~38, so V2's flash stays inside the
footage's natural range while V1's flash was three times larger than any real cut.

Throughput (`tools/bench_engine.py`, aggressive preset, 6 shots / 774 frames, AMF):
1 worker 16.3 fps · 2 workers 28.9 fps · 3 workers 31.6 fps (default `parallel_segments` = 3).

Gates covered by `tests/test_fx.py`: monotone C1 time map with the kill pinned exactly; freeze holds
the kill frame; zero uncovered pixels under extreme shake/zoom/rotation (inverse-corner check, not
reflected borders); spectral jitter limit (< 5 % of motion energy above fps/4) and a snap-free hit
onset; shake never vanishes when the frequency is set high; bit-exact identity with all effects off;
exposure LUT keeps blacks black; game audio kill transient within 10 ms of the impact frame, with and
without a freeze.

## 5. Codex review round 1: outcome

All seven findings were confirmed and fixed: LUT cache eviction crash; neutral camera not exactly
identity; spring normalisation depending on the evaluated timestamps (now analytic peak);
clip-end clamp able to break the kill pin (now source-cadence bound + validation); padding holds
picking up freeze styling (freeze styling now requires `freeze.enabled`); easing consuming footage
during a hold (deceleration now completes before the hold); octave/axis multipliers escaping the
shake band limit (components folded into the band, never dropped).

## 6. Accepted trade-offs

- **Shake moves the crosshair.** The crosshair is baked into the footage, so any translation moves
  it. Amplitudes are small (≤ 13 px at 1080p in the most aggressive preset) and decay within
  ~0.4 s; the "Clean Competitive" and "Minimal" presets disable shake entirely.
- **Kill freezes ring out.** During a freeze the game audio continues from the kill instant at
  normal speed and fades out, so the gunshot lands on the frame instead of being silenced. After the
  freeze the slowed audio resumes from the kill instant, so a short tail can be heard twice, quietly.
- **Slow motion is honest.** (Superseded for the default mode, see section 8.) 30 fps sources slowed to 0.3× use real frames, either nearest
  (`slowmo_mode: nearest`) or a two-frame blend (`blend`). No frames are synthesised and nothing
  is presented as true high-frame-rate footage. Motion blur uses optical flow measured between
  real neighbouring frames to smear moving content; static HUD pixels stay sharp.

## 7. Codex review round 2 (final): outcome

Codex confirmed all seven round-1 fixes as correct and found no critical defects. Its eight new findings
were all confirmed and fixed:

- Lab preview cache key now covers the full resolved preset, exact shot layout, source file
  identity, audio routing and encoder (no stale previews).
- Freeze ring-out hand-off: when the picture resumes, the already-heard stretch of the kill audio
  is held at −12 dB and rises as new material arrives (tested: no full-level replay).
- Flow blur per camera group covers only that group's share of the shutter (content motion is
  integrated exactly once).
- The Lab refuses presets that use the old engine instead of previewing them with a different
  renderer.
- Preset ids (including `extends` members) are restricted to plain names, so the preset API cannot
  read JSON files outside `presets/`.
- Lab UI: stale preset responses ignored; the speed-ramp switch persists both flags; Reset after
  saving returns to the saved preset.

Process note: on this Windows machine, Codex's sandbox rejected every shell command, including
read-only `git diff`, and write mode never ran a command. Round 1 and round 2 reviews were done
from embedded source; Claude implemented the Effect Lab after two failed Codex write attempts.

## 8. Rework of 2026-12-14: what looked unnatural and what changed

Every effect was rendered alone on a real ace before and after. Faults seen in the old frames and
their fixes:

| Seen | Cause | Now |
| --- | --- | --- |
| Double images in slow motion | two-frame blend | `slowmo_mode: flow`: motion-compensated in-between pictures, HUD as its own still layer |
| Zoom jumping about 15% in one frame | attack shorter than a frame | minimum attack in output frames; spring release with a set overshoot |
| Flash, bloom and freeze flash burning out (5.8% white pixels) | lights simply added up | one light budget, highlight-safe exposure curve, soft-knee bloom (at most 0.3%) |
| One nearly white frame at a cut; "zoom" cut magnified to pixels | FFmpeg `fadewhite` / `zoomin` | transitions drawn by the director in both shots, FFmpeg only cross-fades |
| Shake hitting a second time 100-200 ms late (10-66% of kills by preset) | random noise phase | `_wobble` picks, from seeded candidates, the smoothest one that is strongest on the kill |

**Shared clock** (`fx/timing.py`). `SHAPES` holds each effect's lead, minimum attack and default
curves; `effects.timing` (`offset_s`, `attack_scale`, `release_scale`) moves or stretches all of
them together. Slowing down and speeding up have their own length and easing (`speed.decel_*`,
`speed.accel_*`). `freeze.sync_to_beat` rounds the hold to sixteenth notes.

**In-between pictures.** Optical flow is measured in both directions. A pair is interpolated only if
at most 28% of the picture is unreliable (`MAX_UNRELIABLE`: the two directions do not cancel out, or
the warped pictures disagree); otherwise the real frame is shown. The limit was set on 260 frame
pairs around real kills. In a held-out frame test of the prototype, the plain blend scored the
better PSNR (median 22.2 against 21.3 dB) although its pictures were visibly doubled: flow trades
small position errors for sharp pictures.

**Cuts.** Dynamic Montage plans are unchanged except that Dark Phonk and Impact Phonk now hold
freezes on the beat grid, which shifts some cuts; their fingerprints in `tests/golden` were
regenerated. The fingerprint test ignores how a transition is drawn.

Rendered pictures are cached by `PIPELINE_VERSION`; raise it after any change to the look.
