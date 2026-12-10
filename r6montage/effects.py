"""Reusable FFmpeg filter builders. Each function returns filter text for one effect, so
presets only change numbers, never code.

Time inside a segment graph is segment-local output time (t = n / fps).
"""

from __future__ import annotations

import math

from .timeline import Piece, Segment


def _f(x: float) -> str:
    return f"{x:.5f}".rstrip("0").rstrip(".") if x != int(x) else str(int(x))


# ----------------------------------------------------------------------------- retime

def retime_expr(pieces: list[Piece], s0: float, head_hold: float) -> str:
    """setpts expression mapping input time T (seconds from the -ss point) to output time.

    Slow pieces stretch time (frames are duplicated, never invented); speed-ups compress it;
    freezes leave a gap that the fps filter fills by repeating the frame at the freeze point.
    """
    moving = [p for p in pieces if p.kind != "freeze" and p.src_end > p.src_start]
    if not moving:
        return "0"
    parts = []
    for p in moving:
        r0 = p.src_start - s0
        k = (p.out_end - p.out_start) / (p.src_end - p.src_start)
        parts.append((p.src_end - s0, f"{_f(p.out_start - head_hold)}+(T-{_f(r0)})*{_f(k)}"))
    expr = parts[-1][1]
    for r1, e in reversed(parts[:-1]):
        expr = f"if(lt(T,{_f(r1)}),{e},{expr})"
    return expr


def motion_blur_ranges(pieces: list[Piece], s0: float, threshold: float) -> list[tuple[float, float]]:
    """Input-time ranges played faster than `threshold`: blending the skipped real frames there
    is genuine motion blur, not a fake."""
    return [(p.src_start - s0, p.src_end - s0) for p in pieces
            if p.kind != "freeze" and p.speed >= threshold]


# ----------------------------------------------------------------------------- camera

def _env(te: float, attack: float, release: float, t: str) -> str:
    return (f"if(lt({t},{_f(te)}),0,if(lt({t},{_f(te + attack)}),({t}-{_f(te)})/{_f(attack)},"
            f"exp(-({t}-{_f(te + attack)})/{_f(release)})))")


def camera_filter(events: list[dict], duration: float, src_w: int, src_h: int, fps: int, zoom: dict,
                  shake: dict, cubic: bool) -> str | None:
    """Zoom punches, slow push-in and impact shake as one sub-pixel perspective warp."""
    use_zoom = zoom.get("enabled") and events
    use_shake = shake.get("enabled") and events
    drift = zoom.get("drift", 1.0) if zoom.get("enabled") else 1.0
    if not use_zoom and not use_shake and abs(drift - 1.0) < 1e-4:
        return None
    t = f"(on/{fps})"
    amp_max = 0.0
    shake_x, shake_y = [], []
    if use_shake:
        f, decay = shake.get("freq_hz", 6), shake.get("decay_s", shake.get("duration_s", 0.45) * 0.5)  # V1 or V2 keys
        for ev in events:
            amp = shake["amplitude_px"] * (1 + 0.25 * (ev["streak"] - 1)) * (1.0 if ev["anchor"] else 0.6)
            amp = min(amp, shake["amplitude_px"] * 2)
            amp_max = max(amp_max, amp)
            te = ev["t"]
            dt = f"({t}-{_f(te)})"
            gate = f"gte({t},{_f(te)})"
            shake_x.append(f"{_f(amp)}*exp(-{dt}/{_f(decay)})*sin({_f(2 * math.pi * f)}*{dt})*{gate}")
            shake_y.append(f"{_f(amp * 0.7)}*exp(-{dt}/{_f(decay)})*sin({_f(2 * math.pi * f * 1.31)}*{dt}+1.1)*{gate}")
    margin = 1 + 2.4 * amp_max / src_w if use_shake else 1.0
    z_terms = [_f(margin)]
    if abs(drift - 1.0) > 1e-4:
        z_terms.append(f"(1+{_f(drift - 1)}*{t}/{_f(max(duration, 0.1))})")
    if use_zoom:
        punches = []
        for ev in events:
            strength = (zoom.get("punch", 1 + zoom.get("amount", 0.08)) - 1) * (1.0 if ev["anchor"] else 0.5)
            punches.append(f"{_f(strength)}*{_env(ev['t'], zoom['attack_s'], zoom['release_s'], t)}")
        z_terms.append(f"(1+{'+'.join(punches)})")
    z = "*".join(z_terms)
    dx = "+".join(shake_x) if shake_x else "0"
    dy = "+".join(shake_y) if shake_y else "0"
    hw, hh = f"({src_w}/(2*({z})))", f"({src_h}/(2*({z})))"
    cx = f"clip({src_w / 2}+{dx},{hw},{src_w}-{hw})"
    cy = f"clip({src_h / 2}+{dy},{hh},{src_h}-{hh})"
    coords = {
        "x0": f"{cx}-{hw}", "y0": f"{cy}-{hh}", "x1": f"{cx}+{hw}", "y1": f"{cy}-{hh}",
        "x2": f"{cx}-{hw}", "y2": f"{cy}+{hh}", "x3": f"{cx}+{hw}", "y3": f"{cy}+{hh}",
    }
    opts = ":".join(f"{k}='{v}'" for k, v in coords.items())
    return f"perspective={opts}:interpolation={'cubic' if cubic else 'linear'}:eval=frame"


# ----------------------------------------------------------------------------- light & colour

def flash_filter(times: list[float], strength: float, decay: float) -> str | None:
    if not times or strength <= 0:
        return None
    terms = "+".join(f"{_f(strength)}*exp(-(t-{_f(te)})/{_f(decay)})*gte(t,{_f(te)})" for te in times)
    return f"eq=brightness='min({terms},0.9)':contrast='1-0.25*min({terms},0.9)':eval=frame"


def grade_filters(grade: dict, grain: dict, enabled: bool) -> list[str]:
    if not enabled:
        return []
    out = [f"eq=contrast={_f(grade['contrast'])}:saturation={_f(grade['saturation'])}:"
           f"gamma={_f(grade['gamma'])}:brightness={_f(grade['brightness'])}"]
    sh, mi, hi = grade["shadows"], grade["midtones"], grade["highlights"]
    if any(sh + mi + hi):
        out.append(f"colorbalance=rs={_f(sh[0])}:gs={_f(sh[1])}:bs={_f(sh[2])}:rm={_f(mi[0])}:gm={_f(mi[1])}:"
                   f"bm={_f(mi[2])}:rh={_f(hi[0])}:gh={_f(hi[1])}:bh={_f(hi[2])}")
    if grade.get("sharpen", 0) > 0:
        out.append(f"unsharp=5:5:{_f(grade['sharpen'])}:5:5:0")
    if grade.get("vignette", 0) > 0:
        out.append(f"vignette=angle={_f(0.2 + 0.5 * grade['vignette'])}")
    if grain.get("enabled") and grain.get("strength", 0) > 0:
        out.append(f"noise=alls={int(grain['strength'])}:allf=t:all_seed=4242")
    return out


def letterbox_filter(width: int, height: int, cfg: dict) -> str | None:
    if not cfg.get("enabled"):
        return None
    content_h = width / cfg.get("ratio", 2.39)
    bar = int(max((height - content_h) / 2, 0))
    if bar < 2 or width < height:
        return None
    return (f"drawbox=x=0:y=0:w=iw:h={bar}:color=black:t=fill,"
            f"drawbox=x=0:y=ih-{bar}:w=iw:h={bar}:color=black:t=fill")


# ----------------------------------------------------------------------------- geometry

def geometry_graph(label_in: str, label_out: str, width: int, height: int, vertical_mode: str) -> list[str]:
    """Fit the 16:9 gameplay into the output frame without stretching it."""
    if width >= height:
        return [f"[{label_in}]scale={width}:{height}:flags=lanczos,setsar=1[{label_out}]"]
    if vertical_mode == "crop":
        return [f"[{label_in}]crop=ih*{width}/{height}:ih,scale={width}:{height}:flags=lanczos,setsar=1[{label_out}]"]
    # fit_blur: full gameplay in the middle, blurred copy filling the rest.
    return [
        f"[{label_in}]split=2[gbg][gfg]",
        f"[gbg]scale=-2:{height},crop={width}:{height},gblur=sigma=28,eq=brightness=-0.12:saturation=0.8[gbgb]",
        f"[gfg]scale={width}:-2:flags=lanczos[gfgs]",
        f"[gbgb][gfgs]overlay=x=0:y=(H-h)/2,setsar=1[{label_out}]",
    ]


# ----------------------------------------------------------------------------- segment graph

def segment_graph(seg: Segment, *, fps: int, width: int, height: int, src_w: int, src_h: int, s0: float,
                  preset: dict, vertical_mode: str, final_quality: bool, audio_inputs: list[dict],
                  slowmo_audio: str) -> str:
    fx = preset["effects"]
    total = seg.frames / fps
    pieces = seg.pieces
    head_hold = pieces[0].out_end - pieces[0].out_start if pieces and pieces[0].kind == "freeze" else 0.0
    moving = [p for p in pieces if p.kind != "freeze" and p.src_end > p.src_start]
    r_first = min(p.src_start for p in moving) - s0 if moving else 0.0
    r_last = max(p.src_end for p in moving) - s0 if moving else 0.04

    lines: list[str] = []
    v = [f"[0:v]trim=start={_f(r_first)}:end={_f(r_last + 0.001)}"]

    def blend_where(frames: int, ranges: list[tuple[float, float]], tag: str):
        # tmix must not use `enable`: switched on mid-stream it averages with empty buffers (green
        # frames). Blend a parallel copy of the whole stream and pick it with overlay's `enable`.
        enable = "+".join(f"between(t,{_f(a)},{_f(b)})" for a, b in ranges)
        lines.append(",".join(v) + f",split[{tag}a][{tag}b]")
        lines.append(f"[{tag}b]tmix=frames={frames}[{tag}m]")
        v[:] = [f"[{tag}a][{tag}m]overlay=enable='{enable}':eof_action=pass"]

    mb = fx["motion_blur"]
    if mb.get("enabled"):
        ranges = motion_blur_ranges(pieces, s0, mb.get("speed_threshold", 1.25))
        if ranges:
            blend_where(int(mb.get("frames", 3)), ranges, "mb")
    v.append(f"setpts='({retime_expr(pieces, s0, head_hold)})/TB'")
    v.append(f"fps={fps}")
    if preset["speed"].get("slowmo_mode") == "blend":
        slow = [(p.out_start - head_hold, p.out_end - head_hold) for p in pieces if p.kind == "slow"]
        if slow:
            blend_where(2, slow, "sb")
    if head_hold > 0:
        v.append(f"tpad=start_mode=clone:start_duration={_f(head_hold)}")
    v.append(f"tpad=stop_mode=clone:stop_duration=3,trim=end_frame={seg.frames},setpts=N/{fps}/TB")
    cam = camera_filter(seg.events, total, src_w, src_h, fps, fx["zoom"], fx["shake"], final_quality)
    if cam:
        v.append(cam)
    lines.append(",".join(v) + "[vr]")
    lines += geometry_graph("vr", "vg", width, height, vertical_mode)
    post = []
    flash_cfg = fx["flash"]
    if flash_cfg.get("enabled"):
        anchors = [ev["t"] for ev in seg.events if ev["anchor"]]
        ff = flash_filter(anchors, flash_cfg.get("strength", 0.25 * flash_cfg.get("stops", 1.0)),
                          flash_cfg.get("decay_s", flash_cfg.get("release_s", 0.2) * 0.6))
        if ff:
            post.append(ff)
    post += grade_filters(preset["grade"], fx["grain"], fx["color_grade"].get("enabled", True))
    lb = letterbox_filter(width, height, fx["letterbox"])
    if lb:
        post.append(lb)
    post.append("format=yuv420p")
    lines.append(f"[vg]{','.join(post)}[vout]")
    lines += audio_graph(pieces, s0, total, audio_inputs, slowmo_audio)
    return ";\n".join(lines)


# ----------------------------------------------------------------------------- audio

def _atempo_chain(speed: float) -> str:
    parts = []
    while speed > 2.0:
        parts.append("atempo=2.0")
        speed /= 2.0
    while speed < 0.5:
        parts.append("atempo=0.5")
        speed /= 0.5
    parts.append(f"atempo={_f(speed)}")
    return ",".join(parts)


def audio_graph(pieces: list[Piece], s0: float, total: float, inputs: list[dict], slowmo_audio: str) -> list[str]:
    """Selected Medal tracks, mixed and retimed piece by piece to match the video exactly."""
    sr = 48000
    if not inputs:
        return [f"anullsrc=r={sr}:cl=stereo,atrim=duration={_f(total)}[aout]"]
    lines = []
    labels = []
    for i, track in enumerate(inputs):
        lines.append(f"[0:a:{track['audio_index']}]aresample={sr},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                     f"volume={_f(track['gain_db'])}dB[at{i}]")
        labels.append(f"[at{i}]")
    mixed = "amix" if len(labels) > 1 else None
    if mixed:
        lines.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest[amix]")
    src = "amix" if mixed else "at0"
    n = len(pieces)
    lines.append(f"[{src}]asplit={n}" + "".join(f"[ap{i}]" for i in range(n)))
    outs = []
    for i, p in enumerate(pieces):
        out_len = p.out_end - p.out_start
        chain = [f"[ap{i}]"]
        if p.kind == "freeze" or p.src_end <= p.src_start:
            chain.append(f"atrim=start=0:end=0.001,volume=0")
        else:
            chain.append(f"atrim=start={_f(p.src_start - s0)}:end={_f(p.src_end - s0)},asetpts=PTS-STARTPTS")
            speed = p.speed
            if p.kind == "slow" and speed < 0.98:
                if slowmo_audio == "pitch":
                    chain.append(f",asetrate={int(sr * speed)},aresample={sr}")
                elif slowmo_audio == "echo":
                    # The real gunshot at normal speed, then its echo rings through the slowed time.
                    chain.append(f",apad=whole_dur={_f(out_len)},aecho=0.8:0.6:90|180|300:0.45|0.3|0.18")
                else:
                    chain.append("," + _atempo_chain(speed))
            elif abs(speed - 1.0) > 0.02:
                chain.append("," + _atempo_chain(speed))
        chain.append(f",apad=whole_dur={_f(out_len)},atrim=duration={_f(out_len)},asetpts=PTS-STARTPTS[aq{i}]")
        lines.append("".join(chain))
        outs.append(f"[aq{i}]")
    lines.append(f"{''.join(outs)}concat=n={n}:v=0:a=1,apad=whole_dur={_f(total)},atrim=duration={_f(total)}[aout]")
    return lines
