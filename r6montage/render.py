"""The montage pipeline: Medal → selection → music → timeline → segments → overlay → mix → MP4."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from . import audio_mix, effects, history, library, media, medal, music, overlays, selection, tools, validate
from .config import cache_dir, deep_merge, load_preset, load_settings, resolve_dir
from .timeline import Timeline, build_timeline

PIPELINE_VERSION = 13
RESOLUTIONS = {"720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440)}
EFFECT_KEYS = ["speed_ramp", "shake", "zoom", "flash", "motion_blur", "freeze", "rotation", "chromatic", "bloom",
               "beat_pulse", "transitions", "color_grade", "beat_sync", "overlays", "letterbox", "grain"]


class Cancelled(Exception):
    pass


@dataclass
class RenderOptions:
    music_path: str
    preset: str = "clean_velocity"
    duration: float = 45.0
    orientation: str = "horizontal"        # horizontal | vertical
    resolution: str = "1080p"
    fps: int = 30
    min_kills: int = 1                      # round streak needed (3 = 3K or better)
    date_from: str | None = None
    date_to: str | None = None
    operators: list[str] = field(default_factory=list)
    maps: list[str] = field(default_factory=list)
    effects: dict[str, bool] = field(default_factory=dict)
    audio: dict[str, bool] = field(default_factory=lambda: {"game": True, "mic": False, "discord": False})
    mode: str = "final"                     # preview | final
    avoid_used: bool = True
    title: str = ""
    vertical_mode: str = "fit_blur"         # fit_blur | crop
    music_start: float | None = None
    encoder: str | None = None              # auto | amf | cpu (None = settings)
    seed: int = 0
    intensity: float = 1.0
    audio_volumes: dict[str, float] = field(default_factory=dict)  # linear gain, 0..2
    duck_voice: bool = True
    duck_gunshots: bool = True
    editing_mode: str = "smart"             # smart (Smart Sequence) | dynamic (Dynamic Montage)
    sequence: dict = field(default_factory=dict)   # Smart Sequence settings (sequence.DEFAULTS keys)
    kill_ids: list[str] = field(default_factory=list)  # custom selection: only these kills (and their rounds)

    @classmethod
    def from_dict(cls, d: dict) -> "RenderOptions":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        if not isinstance(known.get('seed', 0), int) or not 0 <= known.get('seed', 0) <= 2**31 - 1:
            raise ValueError('Variation seed must be an integer between 0 and 2147483647.')
        intensity = known.get('intensity', 1.)
        if not isinstance(intensity, (float, int)) or not np.isfinite(intensity) or not 0 <= intensity <= 1.5:
            raise ValueError('Effect intensity must be between 0 and 1.5.')
        volumes = known.get('audio_volumes', {})
        if not isinstance(volumes, dict) or any(k not in ('game','discord','mic','music','sfx','combined') or
                not isinstance(v, (int,float)) or not np.isfinite(v) or not 0 <= v <= 2 for k,v in volumes.items()):
            raise ValueError('Audio volumes must be finite numbers between 0 and 2.')
        from . import sequence
        if known.get('editing_mode', 'smart') not in sequence.MODES:
            raise ValueError('Editing mode must be "smart" or "dynamic".')
        if not isinstance(known.get('sequence', {}), dict):
            raise ValueError('Smart Sequence settings must be an object.')
        sequence.config(known.get('sequence'))     # validates ranges
        return cls(**known)


class Progress:
    """Thread-safe progress shared with the web UI."""
    STAGES = [("sync", 3), ("music", 4), ("plan", 1), ("segments", 62), ("overlay", 10), ("audio", 6),
              ("encode", 12), ("validate", 2)]

    def __init__(self, callback=None):
        self.callback = callback
        self.stage, self.fraction, self.message = "queued", 0.0, ""
        self.log_lines: list[str] = []
        self.cancel_event = threading.Event()
        self._lock = threading.Lock()

    @property
    def percent(self) -> float:
        done = 0.0
        for name, weight in self.STAGES:
            if name == self.stage:
                return round(done + weight * self.fraction, 1)
            done += weight
        return 100.0 if self.stage == "done" else 0.0

    def set(self, stage: str, fraction: float = 0.0, message: str = ""):
        with self._lock:
            self.stage, self.fraction = stage, min(max(fraction, 0.0), 1.0)
            if message:
                self.message = message
                self.log(message)
        if self.callback:
            self.callback(self)
        if self.cancel_event.is_set():
            raise Cancelled()

    def log(self, line: str):
        stamp = datetime.now().strftime("%H:%M:%S")
        for ln in str(line).splitlines():
            if ln.strip():
                self.log_lines.append(f"{stamp} {ln}")
        del self.log_lines[:-400]


# ----------------------------------------------------------------------------- planning

def effective_preset(opts: RenderOptions) -> dict:
    preset = load_preset(opts.preset)
    toggles = {k: {"enabled": bool(v)} for k, v in (opts.effects or {}).items() if k in EFFECT_KEYS}
    preset["effects"] = deep_merge(preset["effects"], toggles)
    if opts.effects.get("speed_ramp") is False:
        preset["speed"]["enabled"] = False
    d = preset['effects'].setdefault('director', {})
    d['intensity'] = d.get('intensity', 1.) * opts.intensity
    speed = preset['speed']
    speed['ramp_up_speed'] = 1 + (speed['ramp_up_speed'] - 1) * opts.intensity
    speed['slow_speed'] = max(.25, 1 - (1 - speed['slow_speed']) * opts.intensity)
    for key, fields in {'freeze':('duration_s','push_zoom','desaturate','flash_stops'),
                        'beat_pulse':('amount',), 'zoom':('drift',)}.items():
        for field in fields:
            if field in preset['effects'].get(key, {}):
                preset['effects'][key][field] *= opts.intensity
    if opts.intensity == 0:
        speed['enabled'] = False
        preset['effects']['speed_ramp']['enabled'] = False
        for key in ('shake', 'zoom', 'flash', 'freeze', 'rotation', 'chromatic', 'bloom', 'beat_pulse', 'motion_blur'):
            preset['effects'].setdefault(key, {})['enabled'] = False
    return preset


def output_size(opts: RenderOptions) -> tuple[int, int, int]:
    w, h = RESOLUTIONS.get(opts.resolution, RESOLUTIONS["1080p"])
    if opts.mode == "preview":
        w, h = 960, 540
    if opts.orientation == "vertical":
        w, h = h, w
    fps = int(opts.fps) if int(opts.fps) in (24, 25, 30, 50, 60) else 30
    if opts.mode == "preview":
        fps = min(fps, 30)
    return w, h, fps


def plan(opts: RenderOptions, progress: Progress | None = None, settings: dict | None = None) -> dict:
    settings = settings or load_settings()
    progress = progress or Progress()
    progress.set("sync", 0.1, "Reading Medal database (WAL-safe snapshot)")
    doc = medal.load_clip_document(settings)
    kills = library.build_kills(doc, settings.get("kill_time_offset_s", 0.0))
    progress.set("sync", 1.0, f"{len(kills)} unique kills from {doc['summary']['clips']} Siege clips")
    progress.set("music", 0.1, f"Analysing {Path(opts.music_path).name}")
    analysis = music.analyze(opts.music_path, settings)
    progress.set("music", 1.0, f"{analysis['bpm']:.1f} BPM, {len(analysis['drops'])} drop(s)")
    preset = effective_preset(opts)
    progress.set("plan", 0.2, "Scoring and selecting kills")
    pool = selection.filter_kills(kills, date_from=opts.date_from, date_to=opts.date_to,
                                  operators=opts.operators, maps=opts.maps, min_kills=opts.min_kills)
    if opts.kill_ids:
        # Custom selection: the chosen kills' whole rounds, so a sequence is never cut by the filter.
        plays = {k.play_id for k in pool if k.kill_id in set(map(str, opts.kill_ids))}
        pool = [k for k in pool if k.play_id in plays]
    if not pool:
        raise ValueError("No kills match the filters (date, operator, map, minimum kills).")
    used = history.recent_kill_ids(settings.get("history_recent_montages", 3), settings)
    editing = None
    if opts.editing_mode == "smart":
        from . import sequence
        editing = sequence.config(opts.sequence)
        groups = sequence.select_sequences(pool, preset, opts.duration, editing, used if opts.avoid_used else {},
                                           avoid_used=opts.avoid_used, seed=opts.seed)
    else:
        groups = selection.select_groups(pool, preset, opts.duration, used if opts.avoid_used else {},
                                         avoid_used=opts.avoid_used, seed=opts.seed)
    w, h, fps = output_size(opts)
    tl = build_timeline(groups, analysis, preset, target_s=opts.duration, fps=fps, width=w, height=h,
                        music_start=opts.music_start, seed=opts.seed, editing=editing)
    annotate_music(tl, analysis)
    for msg in analysis.get('warnings', []):
        tl.warnings.append(msg)
    for path in dict.fromkeys(s.video_path for s in tl.segments):
        status = media.audio_status(media.probe_clip(path))
        missing = [r for r in ('game','discord','mic') if opts.audio.get(r) and r not in status['available']]
        if missing:
            tl.warnings.append(f"{Path(path).name}: unavailable separate audio: {', '.join(missing)}; no combined fallback.")
        if opts.audio.get('combined'):
            tl.warnings.extend(status['warnings'])
    progress.set("plan", 1.0, f"{len(tl.segments)} shots, {tl.duration:.1f}s at {fps} fps, {w}x{h}")
    for wmsg in tl.warnings:
        progress.log("WARNING: " + wmsg)
    return {"timeline": tl, "preset": preset, "analysis": analysis, "kills_available": len(pool),
            "used_recently": len(used)}


# ----------------------------------------------------------------------------- segments

def _audio_inputs(probe: dict, opts: RenderOptions, cfg: dict) -> list[dict]:
    want = opts.audio or {}
    out = []
    for role in ("game", "mic", "discord", "combined"):
        if not want.get(role):
            continue
        # Combined and individual streams are mutually exclusive. Never silently substitute a mix.
        if role == 'combined' and any(t['role'] in ('game','mic','discord') for t in probe['audio']):
            continue
        track = media.track_for(probe, 'mixed' if role == 'combined' else role)
        if track:
            out.append({"audio_index": track["audio_index"], "stream_index":track['stream_index'],
                        "role": role, "gain_db": 0})
    return out


def _run_ffmpeg(cmd: list[str], progress: Progress | None = None, total_s: float | None = None,
                stage: str = "", base: float = 0.0, span: float = 1.0) -> None:
    proc = subprocess.Popen(cmd + ["-progress", "pipe:1", "-nostats"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                            creationflags=tools.CREATE_NO_WINDOW)
    err_lines: list[str] = []
    t = threading.Thread(target=lambda: err_lines.extend(proc.stderr), daemon=True)
    t.start()
    for line in proc.stdout:
        if progress and progress.cancel_event.is_set():
            proc.kill()
            raise Cancelled()
        if total_s and progress and line.startswith("out_time_us="):
            try:
                frac = int(line.split("=")[1]) / 1e6 / total_s
                progress.set(stage, base + span * min(frac, 1.0))
            except ValueError:
                pass
    proc.wait()
    t.join(timeout=5)
    if proc.returncode != 0:
        raise tools.ToolError("ffmpeg failed:\n" + "".join(err_lines[-15:]))


def annotate_music(tl: Timeline, analysis: dict) -> None:
    """Give the effect director the music context of every kill: energy and drop hits."""
    curve, step = analysis["energy_curve"], analysis["energy_curve_step"]

    def energy(song_t: float) -> float:
        i = min(max(int(song_t / step), 0), len(curve) - 1) if curve else 0
        return float(curve[i]) if curve else 0.5

    m0 = tl.music.get("start", 0.0)
    from . import composition
    profile = tl.structure.get('profile') or {}
    seed = tl.structure.get('seed', 0)
    for seg in tl.segments:
        start = seg.start_frame / tl.fps
        for ev in seg.events:
            g = start + ev["t"]
            ev["energy"] = round(energy(m0 + g), 3)
            ev["drop"] = any(abs(g - d) <= 1.0 / tl.fps for d in tl.drops)
            ev['accent'] = round(composition.beat_accent(analysis, m0 + g), 3)
            ev['section'] = composition.section_at(analysis, m0 + g)
            ev['seed'] = int(composition.unit_random(seed, seg.shot.get('shot_id', '') + str(ev['t'])) * 1_000_000)
            ev['approximate'] = bool(seg.shot.get('approximate', False))
            if profile:
                # Section modulation is part of the finished plan, also visible in the Lab.
                ev['effect_scale'] = .72 if ev['section'] in ('calm', 'release') else 1.
                if ev['drop']:
                    ev['effect_scale'] = 1.12
        dur = seg.frames / tl.fps
        seg.beats = [(round(b - start, 4), round(energy(m0 + b), 3)) for b in tl.beats if 0 <= b - start <= dur
                     and (not profile or composition.beat_accent(analysis, m0 + b) >= .55)]


def render_segment(seg, *, opts: RenderOptions, preset: dict, tl: Timeline, encoder: str, work: Path,
                   progress: Progress | None = None) -> tuple[Path, Path]:
    probe = media.probe_clip(seg.video_path)
    final_q = opts.mode == "final"
    audio_inputs = _audio_inputs(probe, opts, preset["audio"])
    spec = {
        "v": PIPELINE_VERSION, "seg": asdict(seg), "w": tl.width, "h": tl.height, "fps": tl.fps,
        "effects": preset["effects"], "grade": preset["grade"], "speed": preset["speed"],
        "engine": preset.get("engine", "v1"),
        "audio": audio_inputs, "slowmo_audio": preset["audio"].get("slowmo_audio"), "vm": opts.vertical_mode,
        "enc": encoder, "q": opts.mode, "src": probe["key"],
    }
    spec["seg"]["index"] = 0
    key = hashlib.sha1(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:20]
    vid, wav = work / f"seg_{key}.mp4", work / f"seg_{key}.wav"
    if vid.is_file() and wav.is_file() and vid.stat().st_size > 0:
        touch(vid, wav)
        return vid, wav
    if preset.get("engine") == "v2":
        from .fx import processor
        plan_v2 = processor.plan_segment(seg, preset["effects"], preset["speed"], fps=tl.fps, src_w=probe["width"],
                                         src_h=probe["height"], src_fps=probe.get("fps") or 30.0,
                                         beats=[b for b, _ in seg.beats], beat_energy=[e for _, e in seg.beats])
        tmp_v, tmp_a = work / f"seg_{key}.tmp.mp4", work / f"seg_{key}.tmp.wav"
        processor.render_segment(seg, plan_v2, preset=preset, src_w=probe["width"], src_h=probe["height"],
                                 out_w=tl.width, out_h=tl.height, vertical_mode=opts.vertical_mode, encoder=encoder,
                                 quality="intermediate" if final_q else "preview", audio_inputs=audio_inputs,
                                 video_out=tmp_v, audio_out=tmp_a, work=work,
                                 cancel=progress.cancel_event if progress else None, separate_audio=True)
        tmp_v.replace(vid)
        tmp_a.replace(wav)
        tmp_a.with_suffix('.routing.json').replace(wav.with_suffix('.routing.json'))
        return vid, wav
    moving = [p for p in seg.pieces if p.src_end > p.src_start] or seg.pieces
    s0 = max(min(p.src_start for p in moving) - 0.25, 0.0)
    span = max(p.src_end for p in moving) - s0 + 0.5
    graph = effects.segment_graph(
        seg, fps=tl.fps, width=tl.width, height=tl.height, src_w=probe["width"], src_h=probe["height"], s0=s0,
        preset=preset, vertical_mode=opts.vertical_mode, final_quality=final_q, audio_inputs=audio_inputs,
        slowmo_audio=preset["audio"].get("slowmo_audio", "echo"))
    graph_file = work / f"seg_{key}.filter.txt"
    graph_file.write_text(graph, encoding="utf-8")
    tmp_v, tmp_a = work / f"seg_{key}.tmp.mp4", work / f"seg_{key}.tmp.wav"
    cmd = [tools.ffmpeg(), "-hide_banner", "-y", "-v", "error", "-ss", f"{s0:.4f}", "-t", f"{span:.4f}",
           "-i", seg.video_path, "-/filter_complex", str(graph_file),
           "-map", "[vout]", *tools.video_codec_args(encoder, "intermediate" if final_q else "preview"),
           "-r", str(tl.fps), "-an", str(tmp_v),
           "-map", "[aout]", "-c:a", "pcm_f32le", "-ar", "48000", "-ac", "2", str(tmp_a)]
    _run_ffmpeg(cmd, progress)
    # Legacy picture effects retain their layout, but use the same independent audio engine.
    from .fx import processor
    p = processor.plan_segment(seg,preset['effects'],{**preset['speed'],'ease_s':0},fps=tl.fps,
                               src_w=probe['width'],src_h=probe['height'],src_fps=probe.get('fps',30))
    buses, report = processor.render_audio_buses(p,seg.video_path,audio_inputs,
                preset['audio'].get('slowmo_audio','varispeed'),(seg.head/tl.fps,(seg.frames-seg.tail)/tl.fps),
                l_cut_s=preset['audio'].get('voice_l_cut_s',0.5))
    import soundfile as sf
    sf.write(str(tmp_a),np.concatenate([buses[r] for r in processor.AUDIO_ROLES],axis=1),audio_mix.SR,subtype='FLOAT')
    tmp_v.replace(vid)
    tmp_a.replace(wav)
    return vid, wav


# ----------------------------------------------------------------------------- final assembly

def assemble_graph(tl: Timeline, n_inputs: int, overlay_input: int | None, text_filters: list[str]) -> str:
    fps = tl.fps
    lines = []
    cur = "[0:v]"
    for k in range(1, n_inputs):
        seg = tl.segments[k]
        tr = seg.transition_in
        offset = seg.start_frame / fps
        dur = tr["frames"] / fps
        lines.append(f"{cur}[{k}:v]xfade=transition={tr['xfade']}:duration={dur:.5f}:offset={offset:.5f}[x{k}]")
        cur = f"[x{k}]"
    if overlay_input is not None:
        lines.append(f"{cur}[{overlay_input}:v]overlay=0:0:format=auto:eof_action=pass[ov]")
        cur = "[ov]"
    total = tl.duration
    profile = tl.structure.get('profile') or {}
    fade_in = profile.get('fade_in_s', .25)
    fade_out = min(profile.get('fade_out_s', .6), total / 3)
    post = [f"fps={fps}", f"trim=end_frame={tl.duration_frames}", "setpts=N/{}/TB".format(fps)]
    if fade_in > 0:
        post.append(f'fade=t=in:st=0:d={fade_in}')
    if fade_out > 0:
        post.append(f'fade=t=out:st={max(total - fade_out, 0):.3f}:d={fade_out}')
    post += text_filters
    post.append("format=yuv420p")
    lines.append(f"{cur}{','.join(post)}[vout]")
    return ";\n".join(lines)


def _music_samples(tl: Timeline) -> np.ndarray:
    n = int(round(tl.duration * audio_mix.SR))
    m = music.decode(tl.music["path"], sr=audio_mix.SR, channels=2, start=tl.music["start"],
                     duration=tl.duration + 0.1).astype(np.float64)
    if len(m) < n:
        m = np.pad(m, ((0, n - len(m)), (0, 0)))
    return m[:n]


VOICE_GAP_S = 0.1   # minimum silence between an L-cut and the next shot's first word


def resolve_l_cuts(tl, opts, shots):
    """Keep a phrase that runs past its cut only if nothing else is said there.

    shots: [(segment, 8-channel bus array, voices report)] in timeline order. A phrase that ends
    after its shot is dropped (its samples zeroed, status 'omitted_l_cut') when it would overlap
    any phrase of a later shot (+VOICE_GAP_S), or would run past the end of the montage, unless it
    can instead end exactly at the cut (moved up to its overhang earlier, free of other phrases).
    """
    from .fx.processor import AUDIO_ROLES
    sr = audio_mix.SR
    live = [r for r in ('discord','mic') if opts.audio.get(r) and opts.audio_volumes.get(r,1) > 0]
    def spans(seg, voices):
        t0 = seg.start_frame/tl.fps
        return [(t0+p['output_start'], t0+p['output_end']) for r in live for p in voices.get(r,[])
                if p.get('status')=='placed']
    for k,(seg,data,voices) in enumerate(shots):
        nxt = [s for later in shots[k+1:] for s in spans(later[0],later[2])]   # a very short next shot
        t0, end = seg.start_frame/tl.fps, tl.duration
        lo, hi = seg.head/tl.fps, (seg.frames-seg.tail)/tl.fps
        def clash(a, b):
            return t0+b > end or any(x < t0+b+VOICE_GAP_S and y > t0+a for x,y in nxt)
        for role in ('discord','mic'):
            i = AUDIO_ROLES.index(role)*2
            for p in voices.get(role,[]):
                if p.get('status')!='placed' or not p.get('l_cut_s'):
                    continue
                a, b = p['output_start'], p['output_end']
                if not clash(a, b):
                    continue
                chunk = data[round(a*sr):round(b*sr), i:i+2].copy()
                data[round(a*sr):round(b*sr), i:i+2] = 0
                # Second choice: end the phrase exactly at the cut, i.e. start it up to
                # l_cut_s early, if that stays inside the shot and clear of its other phrases.
                na = hi-(b-a)
                free = na >= lo and not any(q is not p and q.get('status')=='placed' and
                        q['output_end']+VOICE_GAP_S > na and q['output_start'] < hi for q in voices.get(role,[]))
                if free and not clash(na, hi):
                    s0 = round(na*sr)
                    data[s0:s0+len(chunk), i:i+2] = chunk
                    p.update(output_start=s0/sr, output_end=(s0+len(chunk))/sr, l_cut_s=0.0,
                             shifted_s=round(a-na, 3))
                else:
                    p['status'] = 'omitted_l_cut'


def mix_timeline(tl, opts, preset, results):
    """Final mix and audio-only preview share this exact assembly path."""
    import soundfile as sf
    from .fx.processor import AUDIO_ROLES
    n, sr = round(tl.duration*audio_mix.SR),audio_mix.SR
    parts = {r:[] for r in AUDIO_ROLES}
    routing = []
    loaded = []
    for seg in tl.segments:
        wav = results[seg.index][1]
        data,rate = sf.read(str(wav),dtype='float32',always_2d=True)
        if rate != sr or data.shape[1] != 8:
            raise ValueError('Stale audio cache: expected four independent stereo buses.')
        meta = wav.with_suffix('.routing.json')
        info = json.loads(meta.read_text(encoding='utf-8')) if meta.is_file() else {}
        loaded.append((seg,data,info))
    resolve_l_cuts(tl,opts,[(seg,data,info.get('voices') or {}) for seg,data,info in loaded])
    for seg,data,info in loaded:
        length = round(seg.frames/tl.fps*sr)   # the picture's length; only voice may run past it
        for i,role in enumerate(AUDIO_ROLES):
            bus = data[:,i*2:i*2+2]
            parts[role].append({'data':bus if role in ('discord','mic') else bus[:length],
                'start':round(seg.start_frame/tl.fps*sr),
                'fade_in':max(round(.012*sr),round(seg.head/tl.fps*sr)) if role=='game' else 0,
                'fade_out':max(round(.018*sr),round(seg.tail/tl.fps*sr)) if role=='game' else 0})
        routing.append({'shot':seg.index,'tracks':media.audio_status(media.probe_clip(seg.video_path)),
                        'routing':info})
    buses = {r:audio_mix.place_segments(p,n) for r,p in parts.items()}
    kills = [seg.start_frame/tl.fps+ev['t'] for seg in tl.segments for ev in seg.events]
    # A source-clip preview may be requested before a song is chosen: treat that as music off.
    want_music = opts.audio.get('music',True) and opts.audio_volumes.get('music',1)>0 and bool(tl.music.get('path'))
    song = _music_samples(tl) if want_music else np.zeros((n,2))
    mixed, stats = audio_mix.mix_tracks(buses,song,kills,preset['audio'],opts.audio,opts.audio_volumes,
                duck_voice=opts.duck_voice,duck_gunshots=opts.duck_gunshots,
                music_fade_out_s=preset['audio'].get('fade_out_s',1.2))
    stats['routing'] = routing
    return mixed,stats


def render(opts: RenderOptions, progress: Progress | None = None, settings: dict | None = None) -> dict:
    settings = settings or load_settings()
    progress = progress or Progress()
    t_start = time.time()
    if not Path(opts.music_path).is_file():
        raise FileNotFoundError(f"Music file not found: {opts.music_path}")
    planned = plan(opts, progress, settings)
    tl: Timeline = planned["timeline"]
    preset = planned["preset"]
    annotate_music(tl, planned["analysis"])
    encoder = tools.pick_encoder(opts.encoder or settings.get("encoder", "auto"))
    progress.log(f"Encoder: {'AMD AMF (GPU)' if encoder == 'amf' else 'libx264 (CPU)'}")
    work = cache_dir(settings, "segments")

    # 1. Shots, in parallel; cached by their full spec, so re-renders reuse work.
    results: dict[int, tuple[Path, Path]] = {}
    workers = max(1, int(settings.get("parallel_segments", 3)))
    progress.set("segments", 0.0, f"Rendering {len(tl.segments)} shots ({workers} at a time)")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(render_segment, seg, opts=opts, preset=preset, tl=tl, encoder=encoder, work=work,
                               progress=progress): seg.index for seg in tl.segments}
        try:
            for fut in as_completed(futures):
                results[futures[fut]] = fut.result()
                progress.set("segments", len(results) / len(tl.segments),
                             f"Shot {len(results)}/{len(tl.segments)} ready")
        except BaseException:
            progress.cancel_event.set()
            for f in futures:
                f.cancel()
            raise

    # 2. Graphics.
    overlay_file, text_filters = None, []
    title = opts.title or preset["overlay_style"].get("title", "")
    if preset["effects"]["overlays"].get("enabled", True):
        use_hf = opts.mode == "final" and tools.hyperframes_cli() and tools.node()
        if use_hf:
            progress.set("overlay", 0.05, "Rendering graphics with HyperFrames")
            try:
                overlay_file = overlays.render_hyperframes(tl, preset["overlay_style"], title,
                                                           cache_dir(settings, "overlays"), draft=False,
                                                           log=progress.log)
            except (tools.ToolError, subprocess.TimeoutExpired, OSError) as exc:
                progress.log(f"HyperFrames failed, falling back to FFmpeg text: {exc}")
        if overlay_file is None:
            text_filters = overlays.drawtext_filters(tl, preset["overlay_style"], title, settings.get("font_file"))
    progress.set("overlay", 1.0, "Graphics ready")

    # 3. Audio.
    progress.set("audio", 0.1, "Mixing music and gameplay audio")
    sr = audio_mix.SR
    mixed, audio_stats = mix_timeline(tl,opts,preset,results)
    out_dir = resolve_dir(settings, "output_dir")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"{stamp}_{opts.preset}_{opts.orientation}_{'preview' if opts.mode == 'preview' else tl.height}"
    mix_wav = work / f"{name}.mix.wav"
    import soundfile as sf
    sf.write(str(mix_wav), mixed, sr, subtype="FLOAT")
    progress.set("audio", 1.0, f"Mix: {audio_stats['lufs']} LUFS, true peak {audio_stats['true_peak_db']} dBTP")

    # 4. Final encode (to a temp name; never overwrites anything).
    out_file = out_dir / f"{name}.mp4"
    tmp_file = out_dir / f"{name}.partial.mp4"
    inputs = []
    for seg in tl.segments:
        inputs += ["-i", str(results[seg.index][0])]
    ov_idx = None
    if overlay_file:
        ov_idx = len(tl.segments)
        inputs += ["-i", str(overlay_file)]
    inputs += ["-i", str(mix_wav)]
    audio_idx = len(tl.segments) + (1 if overlay_file else 0)
    graph = assemble_graph(tl, len(tl.segments), ov_idx, text_filters)
    graph_file = work / f"{name}.assemble.txt"
    graph_file.write_text(graph, encoding="utf-8")
    quality = "final" if opts.mode == "final" else "preview"
    cmd = [tools.ffmpeg(), "-hide_banner", "-y", "-v", "error", *inputs, "-/filter_complex", str(graph_file),
           "-map", "[vout]", "-map", f"{audio_idx}:a", *tools.video_codec_args(encoder, quality),
           "-r", str(tl.fps), "-c:a", "aac", "-b:a", "320k" if opts.mode == "final" else "160k", "-ar", "48000",
           "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
           "-movflags", "+faststart", "-t", f"{tl.duration:.5f}", str(tmp_file)]
    progress.set("encode", 0.0, "Encoding final video")
    try:
        try:
            _run_ffmpeg(cmd, progress, tl.duration, "encode", 0.0, 1.0)
        except tools.ToolError as exc:
            if encoder != "amf":
                raise
            # The GPU encoder can fail on driver hiccups: fall back to the CPU encoder once.
            progress.log(f"AMD encoder failed ({str(exc)[-200:]}); retrying on the CPU")
            encoder = "cpu"
            vargs = tools.video_codec_args("amf", quality)
            i = cmd.index(vargs[0])
            cmd[i:i + len(vargs)] = tools.video_codec_args("cpu", quality)
            _run_ffmpeg(cmd, progress, tl.duration, "encode", 0.0, 1.0)
        # AAC overshoot depends on the material (measured up to +2.3 dB on heavily limited mixes),
        # so measure the encoded file and, if needed, re-encode only the audio with the exact trim.
        tp_limit = preset["audio"].get("true_peak_db", -1.0)
        for _ in range(2):
            peak = validate.true_peak(tmp_file)
            if peak is None or peak <= tp_limit:
                break
            trim = tp_limit - peak - 0.2
            audio_stats["post_encode_trim_db"] = round(audio_stats.get("post_encode_trim_db", 0) + trim, 2)
            progress.log(f"Encoded audio peaks at {peak:+.1f} dBTP; lowering it {-trim:.1f} dB")
            fixed = out_dir / f"{name}.audiofix.mp4"
            tools.run([tools.ffmpeg(), "-hide_banner", "-y", "-v", "error", "-i", str(tmp_file), "-i", str(mix_wav),
                       "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                       "-af", f"volume={audio_stats['post_encode_trim_db']:.2f}dB",
                       "-c:a", "aac", "-b:a", "320k" if opts.mode == "final" else "160k", "-ar", "48000",
                       "-movflags", "+faststart", "-t", f"{tl.duration:.5f}", str(fixed)])
            fixed.replace(tmp_file)
    except BaseException:
        tmp_file.unlink(missing_ok=True)
        mix_wav.unlink(missing_ok=True)
        raise
    tmp_file.replace(out_file)
    mix_wav.unlink(missing_ok=True)

    # 5. Validate and record.
    progress.set("validate", 0.2, "Validating output")
    report = validate.validate(out_file, width=tl.width, height=tl.height, fps=tl.fps, duration=tl.duration,
                               true_peak_max=preset["audio"].get("true_peak_db", -1.0) + 0.5,
                               full_decode=opts.mode == "final")
    sidecar = {
        "output": str(out_file), "created": stamp, "options": asdict(opts), "preset_name": preset["name"],
        "encoder": encoder, "render_seconds": round(time.time() - t_start, 1), "validation": report,
        "audio": audio_stats, "music": tl.music, "duration": tl.duration, "fps": tl.fps,
        "size": [tl.width, tl.height], "warnings": tl.warnings,
        'structure': tl.structure,
        "shots": [{"cut_in": s.cut_in, "cut_out": s.cut_out, "impact": s.impact_frame,
                   "transition": s.transition_in["type"], **{k: s.shot[k] for k in
                   ("kill_ids", "streak", "headshots", "operator", "map", "date", "score")},
                   'events': s.events}
                  for s in tl.segments],
    }
    out_file.with_suffix(".json").write_text(json.dumps(sidecar, indent=1, default=str), encoding="utf-8")
    if opts.mode == "final" and report["ok"]:
        history.record(str(out_file), tl.kill_ids(), settings)
    try:
        freed = prune_cache(settings)
        if freed:
            progress.log(f"Cache cleanup: deleted {freed:.0f} MB of old intermediates")
    except OSError as exc:   # never fail a finished render over housekeeping
        progress.log(f"Cache cleanup skipped: {exc}")
    progress.set("validate", 1.0, "Valid output" if report["ok"] else f"Validation problems: {report['problems']}")
    progress.stage = "done"
    return sidecar


def list_outputs(settings: dict | None = None) -> list[dict]:
    out_dir = resolve_dir(settings or load_settings(), "output_dir")
    items = []
    for js in sorted(out_dir.glob("*.json"), reverse=True):
        try:
            data = json.loads(js.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        mp4 = js.with_suffix(".mp4")
        if mp4.is_file():
            data["file"] = mp4.name
            items.append(data)
    return items


# Rendered intermediates: safe to delete, re-created on demand. Medal data, probes, music analysis
# and the clip history live in other cache folders and are never touched.
INTERMEDIATES = (("segments",), ("overlays",), ("lab", "previews"), ("audio_preview",))


def touch(*paths: Path) -> None:
    """Mark cached files as just used, so size-limited cleanup keeps them longest."""
    now = time.time()
    for p in paths:
        try:
            os.utime(p, (now, now))
        except OSError:
            pass


def prune_cache(settings: dict | None = None, limit_mb: float | None = None, min_age_s: float = 900) -> float:
    """Delete the least recently used intermediates until they fit the cache limit. Returns MB freed.

    Files written or reused in the last `min_age_s` are kept even above the limit: another render or
    an Effect Lab preview may still be using them."""
    settings = settings or load_settings()
    if limit_mb is None:
        limit_mb = float(settings.get("cache_limit_gb", 2.0)) * 1000
    files = []
    for parts in INTERMEDIATES:
        for f in cache_dir(settings, *parts).rglob("*"):
            try:
                if f.is_file():
                    st = f.stat()
                    files.append((st.st_mtime, st.st_size, f))
            except OSError:
                continue
    total = sum(size for _, size, _ in files)
    budget = max(limit_mb, 0) * 1e6
    cutoff = time.time() - min_age_s
    freed = 0
    for mtime, size, f in sorted(files, key=lambda x: x[0]):
        if total - freed <= budget or mtime > cutoff:
            break
        try:
            f.unlink()
            freed += size
        except OSError:      # in use (Windows) or already gone
            continue
    return round(freed / 1e6, 1)


def clear_cache(settings: dict | None = None) -> float:
    """Delete all rendered intermediates. Returns MB freed. Medal data and the clip history are untouched."""
    settings = settings or load_settings()
    freed = 0
    for parts in INTERMEDIATES:
        folder = cache_dir(settings, *parts)
        for f in folder.rglob("*"):
            if f.is_file():
                freed += f.stat().st_size
        shutil.rmtree(folder, ignore_errors=True)
    return round(freed / 1e6, 1)
