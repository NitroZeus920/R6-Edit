# Audio engine: independent tracks and natural-speed voice

Status: implemented 2026-12-10 (started by Codex, finished and verified by Claude).

## Root cause of "all sounds are mixed together"

Every Medal recording in the library (67 files checked with FFprobe) has five stereo audio
streams, always in this order so far, but the code does not rely on the order:

| audio index | stream index | `name` tag     | role               |
|-------------|--------------|----------------|--------------------|
| 0           | 1            | `All Audio`    | combined mix (game + Discord + mic) |
| 1           | 2            | `RainbowSix`   | game               |
| 2           | 3            | `MedalEncoder` | Medal's own sounds (never used) |
| 3           | 4            | `Discord` / `Discord.exe` | Discord |
| 4           | 5            | `Microphone`   | microphone         |

Medal stores the track name in the MP4 `name` tag. The old probe read `title`, then
`handler_name`, which is always `SoundHandler`. Every stream was therefore classified as
"game", and the first one (`All Audio`, the combined mix) was used as game audio. The mic and
Discord switches found no track, so the combined mix played whatever the switches said.

Fix (`media.py`): read `title`, then `name`, then `handler_name`; classify by name; an unnamed
single stream is treated as `mixed`, never as game. The probe cache key changed
(`audio-v2:`), so old wrong classifications are not reused.

## Routing

`render._audio_inputs` maps each enabled role to its own stream by role, not by position.
The combined stream is used only when the user enables "Combined-only recordings" and the
recording has no identified individual tracks; a combined stream is never mixed together with
individual ones, so nothing is heard twice. Missing tracks produce a plan warning.

Each segment renders four separate stereo buses (`game`, `discord`, `mic`, `combined`) into an
8-channel float WAV, plus a `.routing.json` sidecar (inputs and per-phrase voice decisions).
`render.mix_timeline` assembles them; the final render, the 8-second clip preview and the
montage audio preview all use this same function.

## Speed

- **Game** follows the picture's time map (varispeed), so gunshots stay on their frames.
- **Discord and mic** are never resampled (`voice.py`). Speech is split into phrases at quiet
  gaps (energy-based; there is no speech recognition, so boundaries are pauses, not guaranteed
  word boundaries). Each phrase is copied sample-for-sample at 1x and placed where its first
  sample appears in the picture.
- **L-cuts.** A phrase that starts in a shot may finish up to `voice_l_cut_s` (preset `audio`,
  default 0.5 s) after the cut, under the next shot, staying in sync with the picture. Each shot's
  voice buses are rendered that much longer; `render.resolve_l_cuts` then decides with the whole
  montage in view: the overhang is kept only if no phrase of a later shot starts within it
  (+0.1 s gap) and the montage has not ended. Otherwise the phrase is moved earlier so it ends
  exactly at the cut (if that room is free inside its shot), else it is removed completely.
- A phrase is **omitted** rather than cut or sped up when it is already in progress at the
  shot's first visible frame, does not fit even with the L-cut allowance, or is rejected as
  above. Game and combined audio are trimmed to the shot's own length; only voice may overhang.
- **Music** is independent of video speed.

Measured on identical 30 s montage plans (test song, seed 3), speech kept without / with L-cuts:
Clean Velocity 5.9 s → 9.0 s, Aggressive Velocity 4.5 s → 6.9 s, Cinematic 10.2 s → 11.5 s; no
L-cut had to be dropped for a collision. In a final 720p render the part of each L-cut played
after the cut correlates with the original voice stream at 0.15–0.67 (noise floor ≈ 0.03).
Phrases already in progress when a shot starts are still omitted; a J-cut (starting the voice
slightly before the cut) would be the next step.

## Mixing (`audio_mix.mix_tracks`)

Per bus: loudness-level to a reference (bounded +18 dB makeup, never applied to near-silence),
then the user's linear volume (0–200%). Game gets the kill boost; music gets a 30 ms fade-in,
the preset fade-out, ducking while voice is active (stereo power, so antiphase channels do not
cancel) and optional ducking around kills. Master: normalise down to the preset target
(default −14 LUFS), look-ahead limiter, true-peak ceiling. Mastering only attenuates, so it never
undoes a volume the user turned down. Optional sound effects are quiet synthesized impacts
(no asset files). Segment joins get 12–18 ms fades on the game bus; voice phrases have 12 ms
fades of their own.

## Verification

- `tests/test_independent_audio.py`: Medal `name` metadata and reordered streams, combined-only
  opt-in, voice PCM and duration unchanged under 0.5x/2x ramps, long phrases omitted not sped
  up, game transients on the picture time map, mute/volume survive mastering, ducking, volume
  validation, real FFmpeg stream isolation, no-song preview, preview pruning, L-cut kept /
  moved to the cut / dropped, 1x samples through an L-cut.
- `tools/audio_verification.py` renders ten short test videos from a real recording (game only,
  Discord only, mic only, all, none, slow/fast gameplay with natural Discord, velocity, music,
  effects), checks placed voice PCM against the source (error < 1e-5, identical length) and
  checks that the all-off export decodes to exact digital silence. Results: `/audio-tests`.
- End-to-end final renders (Clean Velocity, 30 s, 720p): each Discord phrase placed in the
  Discord-on MP4 correlates with the original Discord stream (0.65, 0.25); in the Discord-off
  MP4 the same positions give 0.06 and 0.03, while mic phrases are equally present in both.

## Limits

- Phrase detection is energy based; a quiet word after a long pause can be treated as a new
  phrase and omitted at a cut.
- Recordings with only a combined track cannot be separated; the UI says so instead of pretending.
- The audio preview previews are written to the output folder; only the newest five are kept.
