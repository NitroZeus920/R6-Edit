# R6 Montage Generator

Turns your Medal.tv Rainbow Six Siege clips into beat-synced montages automatically. Everything runs
locally with FFmpeg, Python and HyperFrames: no AI model, no LLM API, no account, no upload.

```
Medal database ──► kills, headshots, 3K/4K/Ace, operators, maps, clip paths
Your song ───────► BPM, beats, downbeats, drops, energy
                   │
                   ▼
   scoring + selection ──► beat-synced timeline ──► FFmpeg segments (speed ramps, shake, zoom,
                                                    flash, motion blur, freeze, grade)
                                                  ──► HyperFrames kill badges / title
                                                  ──► loudness-balanced audio mix
                                                  ──► MP4 (AMD AMF or CPU) ──► validation
```

## Install (once)

Double-click **`install.bat`**. It:

- finds or installs (via `winget`) Python 3.12, FFmpeg (Gyan full build) and Node.js LTS;
- creates `.venv` and installs `requirements.txt` (numpy, scipy, librosa, soundfile, pytest);
- runs `npm install` (HyperFrames 0.10.30, pinned) and downloads its headless Chrome;
- finishes with `python -m r6montage.cli doctor`, which lists anything missing.

`winget` installs accept the packages' licence agreements on your behalf. If you prefer, install
Python 3.11+, FFmpeg and Node 22+ yourself first and the script will just use them.

## Use

1. Put songs (MP3, WAV, FLAC, M4A, OGG) in the `music` folder, or use **Browse…** in the app.
2. Double-click **`start.bat`**. The app opens at <http://127.0.0.1:8765/> (on first run it installs
   the dependencies first). Close the black window to stop it.
3. Choose a song, a preset, duration, orientation, resolution, FPS, filters, effects and audio
   tracks.
4. **Show shot plan** lists which kills will be used and where they land on the beat.
   **Generate preview** renders a quick 540p version (~1 minute). **Render final MP4** renders full
   quality with HyperFrames overlays.
5. Finished videos appear under **Your montages** and in the `output` folder, each with a `.json`
   sidecar describing the settings, clips used, loudness and validation result.

Medal is re-read on every start and with **Sync Medal**, so new clips are picked up automatically.

### Kill timing

Medal's kill bookmarks are sometimes off by 1-2 seconds for a whole recording. The generator finds
the orange kill marker Siege draws on the crosshair and moves each kill onto it, so shots no longer
cut before the kill or show the aftermath (one-time check of about a minute, then cached). Every
shot also stays on screen at least 0.75 s after its kill. Details: `docs/kill_sync.md`.

### Editing modes

Under the preset you choose how rounds are edited (any preset works with either):

- **Smart Sequence** (default): a 3K, 4K, clutch or Ace stays together, in order, from one
  recording. Kills play at natural speed and land on the beat; the waiting between them is sped up
  (up to 4×, adjustable) and slows back to normal before each kill; very long waits become a clean
  cut inside the same recording. A chosen round is never cut short: the montage runs a little
  longer instead, or the round is left out with a warning.
- **Dynamic Montage**: the previous editor, unchanged. Every kill is its own fast highlight and
  clips switch quickly on the beat.

"Smart Sequence settings" holds the maximum speed, the maximum gap between related kills, and
switches for internal cuts, preferring complete multikills and preserving full sequences.
Details and measurements: `docs/smart_sequence.md`.

### Effect Lab

The **Effect Lab** tab tunes effects on a single kill before you commit to a whole montage:

1. Pick a clip and kill (multikills can preview any of their kills) and a preset to start from.
2. Set the situation: music energy at the kill, whether it lands on a drop, and a tempo for beat
   pulses. Effects only fire on kills strong enough for them, so the same settings behave
   differently on a single kill and on an ace on the drop.
3. Switch effects on or off and adjust their size, timing, easing and activation thresholds. The
   timing curves (speed, zoom, shake, roll, flash, bloom, colour split) update as you move a slider;
   the line under the graph says which effects the kill fires.
4. **Render preview** renders the shot twice with the same engine as final montages: once edited,
   once untouched. Compare them with the wipe slider or side by side, step frame by frame, or play
   at ½× or ¼×.
   The **Effect intensity** panel on the right is the quick way in: choose one effect, see its curve
   around the kill, and set intensity, duration and animation curve. "Preview this effect alone"
   renders it with every other effect off; "Copy effect settings" copies its preset JSON.
5. **Save preset** stores your settings as `presets/user_<name>.json`. The preset appears (marked ★)
   in the montage preset list and stays there for future montages. Built-in presets are never
   modified; **Reset** discards unsaved Lab changes.

### Command line

```
.venv\Scripts\python.exe -m r6montage.cli doctor          # check dependencies
.venv\Scripts\python.exe -m r6montage.cli sync            # re-read Medal, print library stats
.venv\Scripts\python.exe -m r6montage.cli analyze music\song.mp3
.venv\Scripts\python.exe -m r6montage.cli plan --music music\song.mp3 --preset cinematic --duration 60
.venv\Scripts\python.exe -m r6montage.cli render --music music\song.mp3 --preset dark_phonk --duration 45 ^
    --vertical --min-kills 3 --title "SEASON 4" [--preview] [--resolution 1440p] [--fps 60] ^
    [--operator Ash --map Bank --date-from 2026-10-01] [--disable shake --disable grain] [--mic] [--discord] ^
    [--editing smart|dynamic] [--max-speed 4] [--max-gap 120] [--no-internal-cuts]
.venv\Scripts\python.exe -m r6montage.cli verify          # re-check kill timestamps against game audio
.venv\Scripts\python.exe export_r6_clips.py --live -o r6_clips.json   # plain JSON export
```

## Presets

V3 adds four featured styles while retaining the previous presets:

| Style | Composition and treatment |
| --- | --- |
| Clean Velocity | Short opening, musical climax, brief smooth speed changes and restrained impacts. |
| Impact Phonk | Bass-led pacing, shorter clips, alternating accent combinations and sparse strong transitions. |
| Dark Cinematic | Longer connected plays, gentle camera drift, restrained bloom and a longer ending. |
| Competitive Highlights | Chronological multi-kill plays, real-time speed, natural colour and prominent game audio. |

**Song section** offers locally ranked music windows. **Variation seed** reproduces a plan
with the same inputs and clip history; **New variation** changes the seed. **Effect intensity**
scales camera, lighting and velocity treatment; zero keeps playback at real time.
The CLI also accepts `--seed 7 --intensity 0.8 --music-start 25.7`.

Local real-footage comparisons are available at <http://127.0.0.1:8765/samples> after
running the sample tools. See `docs/v3_progress.md` and `docs/v3_references.md` for evidence,
limitations and the remaining milestones. These additions do not yet implement hybrid/custom
selection, generic game imports, online music discovery or partial regeneration.

Previous styles:

| Preset | Pacing and motion | Effects (fire only when a kill is strong enough) | Look |
| --- | --- | --- | --- |
| Aggressive Velocity | beat cuts, 1.9× → 0.3× cubic ramps | zoom punch + kick on most kills; rotation and colour split only on big multikills; beat pulses on loud beats | punchy grade, flash/whip transitions |
| Cinematic | downbeat cuts, long 0.35× quint-eased slow-mo | 270° shutter blur, slow push-ins, highlight bloom, desaturated freeze on 4K+; no flash, almost no shake | teal-orange, 2.39 letterbox, grain, dissolves |
| Clean Competitive | chronological, real-time, brief 0.6× dip | small zoom and soft exposure lift on strong kills only; no shake, no blur | natural colours, hard cuts |
| Dark Phonk | beat cuts, 1.7× → 0.3× expo ramps | springy bouncing zoom, slow heavy wobble, bloom, colour split, crushed freeze on 3K+, bass-beat pulses | crushed purple grade, heavy grain |
| Minimal Beat Sync | kill exactly on the beat, no ramps | none: pixel-identical footage | subtle grade, no overlays |

Presets are JSON files in `presets/`. Each one overrides `presets/_base.json` (scoring weights,
selection, pacing, speed ramp, every effect's parameters, grade, overlay style and audio levels).
Copy one to make your own; it appears in the app automatically. Files starting with `_` are hidden.

## How it works

**Medal.** Medal's live database (`%APPDATA%\Medal\medal-<id>.db`, guest db ignored) is never
opened directly. The `.db` and its `-wal` are copied into `cache\medal\`, the copy is checked
(size/mtime must be unchanged during the copy, otherwise it retries; `PRAGMA quick_check`), and
the WAL is merged into the copy only. Videos are only ever read. Per kill, Medal stores a bookmark
with `time` (seconds from the start of that clip file), `timestamp` (wall clock), the label
(`Kill`, `3K`, `4K`, `Ace`) and `headshot`. The same kill recorded in overlapping clips is merged by
wall-clock time (within 150 ms); the clip with the most footage around the kill is used. Kills are
grouped into rounds ("plays") so a double kill is recognised even though Medal labels it `Kill`.

**Timestamps were verified** before building the editor: on screen, the round counter
(e.g. "3 VS 3" → "3 VS 2") changes at Medal's timestamp, with the shot 0.1–0.2 s earlier; on all
166 kills, game-audio transients cluster around the timestamp (median −0.05 s, 39% within
±0.15 s versus 22% in control windows). No offset is needed (`kill_time_offset_s` in
`config/settings.json` exists if Medal ever changes).

**Selection.** Shots are scored (kill, headshot, streak bonus for 3K/4K/Ace, fast follow-up
kills) with penalties for footage used in the last 3 montages and for repeating operators and
maps. Kills from the same real moment are never shown twice. 4K/Ace rounds become multi-shot
stories. Clip usage history lives in `cache\history\used_kills.json` (**Reset clip history** in the
app).

**Music.** librosa beat tracking refined by a global tempo/phase grid fit and onset snapping
(median beat error 6 ms on the synthetic test track); downbeats from bass hits and harmony
changes; drops from phrase-level jumps in loudness and bass. Results are cached per file.

**Timeline.** The best play's kill is placed on the main drop; weaker plays build up to it,
strongest plays follow, the second-best closes. Each shot is normal speed → speed-up → slow-mo
around the kill (impact exactly on a beat) → optional freeze → back to normal, with cuts on beats
or downbeats depending on energy. Slow-mo never reads outside the clip.

**Rendering (Effects Engine V2).** Each shot is decoded by FFmpeg as raw frames and rendered in
Python/OpenCV from continuous curves, then FFmpeg applies the framing, colour grade and letterbox
and encodes it. All impact effects share one clock (`fx/timing.py`): they peak together on the kill
and take at least a few frames to get there, so nothing jumps within one frame. A shot *director* rates every kill (streak, headshot, music energy, drops, recent
kills) and only fires the effects whose activation thresholds that kill passes, so small kills stay
clean and multikills on a drop get the full treatment. Speed changes follow an eased, continuous
speed curve whose integral is pinned so the kill frame lands exactly on the beat. Camera zoom,
band-limited shake, kick and rotation are one transform with an automatically smoothed overscan
(no black borders, no zoom pumping). Flash, zoom and whip transitions are drawn by the same engine
in both shots, so movement and light carry across the cut. Motion blur integrates real frames across a virtual shutter,
including the camera move, plus optical-flow blur on fast footage (static HUD stays sharp).
Exposure flashes work in linear light with a highlight roll-off (blacks stay black); bloom,
chromatic aberration and freeze desaturation are available per preset. Game audio is retimed
with exactly the same curve as the picture. Shots render in parallel (about 30 fps total on a
Ryzen 5 5600X with 3 workers) and are cached; shots are joined with short cross-fades; HyperFrames
renders the kill badges and title as a transparent overlay (preview mode uses FFmpeg text instead,
for speed). Encoding uses AMD AMF (`h264_amf`) when a real test encode succeeds, otherwise libx264.
Design notes and measurements: `docs/effects_v2_design.md`.

**Audio.** Game, Discord, microphone, music and sound effects each have their own switch and
volume (0–200%). Each Medal stream is identified by its name tag (`RainbowSix`, `Discord`,
`Microphone`), never by position; Medal's combined "All Audio" stream is only used when you
enable "Combined-only recordings" for clips without separate tracks. Game audio follows the
speed ramps so gunshots stay on their frames; Discord and microphone always play at their
original speed and pitch: a sentence may run up to half a second into the next shot (an L-cut)
when nothing else is said there; one that still does not fit is left out rather than cut in half
or sped up. Music ducks under conversations and, optionally, around kills; the mix
is normalised to −14 LUFS with a true-peak limiter. AAC encoding can push peaks up by 1–2 dB, so
the encoded file is measured and, if it peaks above −1 dBTP, only the audio is re-encoded slightly
quieter (the sidecar records this as `post_encode_trim_db`). "Audio preview / solo" (under the
audio switches) plays 8 seconds of one recording, or the planned montage, through the same mixer
as the final render. Details and measurements: `docs/audio_engine.md`.

**Validation.** Every output is probed: resolution, FPS, duration, codecs, loudness, true peak,
and a full decode to catch corrupt frames. If the AMD encoder fails mid-render the encode is
retried on the CPU; a failed encode deletes its half-written `.partial.mp4`.

## Honest limits

- **60 FPS:** your clips are 30 fps. A 60 fps export shows each gameplay frame twice; only the
  zooms, shake and transitions move at 60. No frames are invented.
- **1440p** is upscaled from 1080p: sharper delivery on YouTube, no extra detail.
- Slow motion (`slowmo_mode: flow`) estimates in-between pictures from the two real frames around
  them; that is an estimate, not true high-frame-rate footage. When the motion cannot be followed
  (hard recoil, whip pans) the real frame is shown instead, so those moments step visibly. Small
  text over a fast-moving weapon can still bend slightly. `blend` and `nearest` use real frames only.
- Camera shake moves the whole picture, including the crosshair baked into the footage (small,
  short movements; off in Clean Competitive and Minimal).
- Final renders with overlays take a few minutes (HyperFrames renders every overlay frame in
  headless Chrome); previews take about a minute.

## Privacy

Everything stays on this PC. The web server only listens on `127.0.0.1` and refuses requests from
other sites. HyperFrames telemetry and update checks are switched off (`HYPERFRAMES_NO_TELEMETRY`,
`DO_NOT_TRACK`, `HYPERFRAMES_NO_UPDATE_CHECK`). Nothing reads Medal's login data.

## Files

| Path | Contents |
| --- | --- |
| `start.bat`, `install.bat`, `install.ps1` | launcher and installer |
| `r6montage/` | the application (medal, library, selection, music, timeline, effects, overlays, audio_mix, render, validate, server, cli) |
| `web/` | the local web UI |
| `presets/`, `config/settings.json` | presets and settings (ports, folders, encoder, font) |
| `export_r6_clips.py` | standalone Medal → JSON exporter |
| `tools/make_test_track.py` | synthetic song with known tempo and drop, for testing |
| `tests/` | `.venv\Scripts\python.exe -m pytest tests` |
| `cache/` | safe to delete (or **Clear cache**); rebuilt automatically. Rendered intermediates (shots, graphics, Effect Lab previews) are kept under `cache_limit_gb` in `config/settings.json` (default 2 GB): after every render and at startup the least recently used ones are deleted |
| `output/` | your montages |

## Troubleshooting

- **"Missing: ffmpeg/node…"** banner: run `install.bat` again.
- **Port 8765 busy:** the app is already running in another window; change `server_port` in
  `config/settings.json` to run a second copy.
- **No AMF encoder:** update the AMD driver; until then the CPU encoder is used automatically.
- **Medal not found:** set `medal_db` in `config/settings.json` to the full path of your
  `medal-<id>.db`.
- **A render failed:** the log in the app shows FFmpeg's error. A video that rendered but failed
  validation is kept, marked "check" in the app, and its `.json` lists the problems.
