# V3 development progress

## Scope and order agreed with the owner

Keep automatic generation primary; retain the working V2 renderer and Effect Lab.
1. References + comparable real-footage samples + composition/effects + 3–4 styles.
2. Unified, seeded plan with explicit selected/excluded/locked events and conflicts.
3. Automatic / hybrid / custom source selection and simple sequence adjustments.
4. Game adapters, generic video imports, source library.
5. Licensed optional music discovery, partial regeneration, UI/performance polish.

## Checkpoint

`706feef` — working V2 plus isolated Effect Lab JavaScript and render-button tests.
Private media, music, databases, caches and credentials stay local and out of Git.

## Current milestone

Implemented: research-informed composition and four distinct style candidates.
All aesthetic quality claims require actual local video comparisons, not unit tests.
Baseline source is extracted under ignored `work/v3/checkpoint`; samples go under
ignored `output/v3_*.mp4`. `tools/v3_samples.py` disables history recording and reuse
penalties for fair experiments; it never restores/overwrites the production history.

## Evidence and limits

Reference notes: `docs/v3_references.md` (access/observations separated from proposals).
TikTok search failed in the built-in browser; do not claim its videos were watched.
Existing V2 design measurements are historical claims, not new V3 measurements.

### Implemented and checked

- Four featured presets: Clean Velocity, Impact Phonk, Dark Cinematic, Competitive Highlights.
  Legacy presets and Effect Lab remain available.
- Seeded selection and accent variation; local energy/beat/bass/transient analysis,
  heuristic sections, confidence warnings and ranked song windows.
- Opening/build/climax/ending composition. Snapped story layouts are simulated before
  positioning a multi-kill climax, so preceding shots cannot push it beyond the drop.
- Strong accents have budgets and cooldowns. Clean impact envelopes peak on the kill.
  Song energy affects context, speed and effect strength; presets use different pacing.
- Cropped kills are removed from plan/history metadata. Source event metadata is matched
  by kill ID through the time map. Beat-sync-off and intensity-zero settings are respected.
- UI: song-window choice, intensity, seed/new variation, simple sequence cards,
  featured/legacy grouping and a local comparison page at `/samples`.
- 98 Python tests and 3 JavaScript render-handler tests passed. A separate local matrix of
  32 plans (four styles, 10/30 seconds, 30/60 fps, two seeds) had no duplicate kill IDs,
  invisible listed events or out-of-bounds footage; nonchronological climax anchors
  landed within half a frame of the selected drop. This matrix uses the owner's current
  library and is not proof for every possible Medal dataset.
- Built-in browser: a 10.3-second Clean Velocity preview completed in 14.3 seconds,
  validated and loaded in the player with AMF encoding. Preview deliberately caps
  output to 30 fps/540p even with 60 fps selected for final export. The new preset's
  Effect Lab graph updated successfully; all nine sample-page players loaded without
  media or JavaScript errors. The test server was stopped; the main server remains
  available on localhost port 8765.
- `pytest.ini` limits discovery to `tests/`, avoiding collection of the archived
  checkpoint's duplicate test modules under ignored `work/`.

### Real local sample results

Six complete 720p/30 exports plus a controlled same-kill effect pair were rendered.
No source recording was modified; sample scripts do not record production usage history.

| Sample | Video duration | Render wall time | Shots |
| --- | ---: | ---: | ---: |
| Checkpoint Aggressive Velocity | 29.7 s | 55.3 s | 7 |
| Checkpoint Cinematic | 29.8 s | 38.3 s | 4 |
| Clean Velocity | 29.7 s | 39.5 s | 15 |
| Impact Phonk | 29.7 s | 48.0 s | 17 |
| Dark Cinematic | 29.2 s | 38.2 s | 6 |
| Competitive Highlights | 29.7 s | 32.3 s | 10 |

The six files decoded without errors; measured loudness was -14.1 to -14.2 LUFS,
true peak -1.6 to -2.1 dBTP. They use AMD AMF encoding, with the existing local CPU/OpenCV
frame processor. GPU encoding does not imply the effects or decoding run on the GPU.
Different source windows, shot counts and effects mean these times are not a controlled
renderer speed benchmark. There is no claim of improved speed based on these totals.

The controlled pair uses 88 identical output timestamps, the same source kill at
119.756 s, impact at output 1.433 s, the same speed map, grade, geometry and game audio.
Only camera/light settings differ; both are rendered with the current renderer, using
archived V2 versus Clean Velocity settings. It is not a frozen old-renderer comparison.

### Limits and next decision

Visual quality is not certified by passing tests. The local sample page is the concrete
review deliverable for the owner before expanding the preset set. Browser checks cover
UI operation and playback loading, not a human listening evaluation of every soundtrack.
Public video observations are sampled, not full frame-by-frame or audio-sync audits.
The beat/downbeat/drop/section analysis is heuristic, not semantic music understanding;
weak rhythmic confidence is surfaced. Medal timestamps may still be approximate; these
changes do not establish ground-truth kill detection accuracy.

Next: evaluate full edits with the owner, then build explicit included/excluded/locked
event constraints and the three selection modes on a shared plan. Universal adapters,
library management, music discovery and partial regeneration follow the agreed order.

## Not yet implemented

The three selection modes, universal metadata adapters, source-library imports,
online music discovery and full partial-regeneration UI remain later milestones.
