"""Local energy-based phrase editing. Speech samples are copied at 1x, never resampled.

No speech recognition: boundaries are quiet gaps, not guaranteed linguistic word boundaries.
Phrases that cannot fit between the shot's cuts are omitted instead of sped up.
"""
import numpy as np
from .audio_mix import SR


def phrases(data, sr=SR):
    block = max(1, round(.02 * sr))
    count = len(data) // block
    if not count:
        return []
    rms = np.sqrt(np.mean(data[:count*block].reshape(count, block, -1)**2, axis=(1,2)))
    threshold = max(.003, float(np.max(rms)) * .07)
    active = rms > threshold
    # Bridge short syllabic gaps; keep longer pauses as safe edit points.
    edges = np.flatnonzero(np.diff(np.r_[False, active, False].astype(int)))
    runs = []
    for a,b in zip(edges[::2], edges[1::2]):
        if runs and a-runs[-1][1] <= 9:
            runs[-1][1] = int(b)
        else:
            runs.append([int(a),int(b)])
    return [(max(0,a*block-round(.04*sr)), min(len(data),b*block+round(.07*sr)))
            for a,b in runs if (b-a)*block >= .10*sr]


def natural_voice(data, source_start, tm, n, bounds, sr=SR, overhang_s=0.0):
    """Place phrases at 1x between the shot's cuts.

    overhang_s > 0 allows an L-cut: a phrase that starts in this shot may finish up to overhang_s
    after the cut. The buffer is then n + overhang samples long; whether the overhang is kept is
    decided later by the montage mixer, which can see the next shot (render.mix_timeline).
    """
    extra = max(0, round(overhang_s*sr))
    out = np.zeros((n+extra,2),np.float32)
    lo, hi = max(0,round(bounds[0]*sr)), min(n,round(bounds[1]*sr))
    report = []
    cursor = lo
    source_lo, source_hi = float(tm.source_time(bounds[0])), float(tm.source_time(bounds[1]))
    for a,b in phrases(data,sr):
        onset, end = source_start+a/sr, source_start+b/sr
        # A phrase already in progress when the shot starts is never joined mid-word. Without an
        # L-cut allowance it must also end inside the shot; with one, it only has to start inside.
        late = onset >= source_hi if extra else end > source_hi
        if onset < source_lo or late or a == 0 or b == len(data):
            report.append({'source_start':onset,'source_end':end,'status':'omitted_boundary'})
            continue
        desired = tm.output_time_of(onset)
        if desired is None:
            continue
        length = b-a
        start = max(cursor, round(desired*sr))
        if extra and start+length <= hi+extra:
            pass    # in sync with the picture, possibly as an L-cut (the mixer may still shift it)
        elif end > source_hi:
            report.append({'source_start':onset,'source_end':end,'status':'omitted_boundary'})
            continue
        else:
            start = max(cursor, min(start, hi-length))   # pull earlier so it ends by the cut
        if start+length > hi+extra:
            report.append({'source_start':onset,'source_end':end,'status':'omitted_no_room'})
            continue
        chunk = data[a:b].copy()
        fade = min(round(.012*sr),length//2)
        chunk[:fade] *= np.linspace(0,1,fade)[:,None]
        chunk[-fade:] *= np.linspace(1,0,fade)[:,None]
        out[start:start+length] += chunk
        cursor = start+length+round(.04*sr)
        report.append({'source_start':onset,'source_end':end,'output_start':start/sr,
                       'output_end':(start+length)/sr,'status':'placed','speed':1.0,
                       'l_cut_s':round(max(0,start+length-hi)/sr,3)})
    return out, report
