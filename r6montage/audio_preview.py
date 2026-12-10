"""Short local audio solos using the production routing, time map and final mixer."""
import json
import uuid
from pathlib import Path
import numpy as np
import soundfile as sf
from . import media, render
from .config import cache_dir, resolve_dir
from .fx import processor
from .timeline import Piece, Segment, Timeline


def _prune(folder, keep=5):
    """Previews are disposable: keep only the newest few so the output folder does not fill up."""
    old = sorted([*folder.glob('audio_preview_*.wav'), *folder.glob('audio_montage_*.wav')],
                 key=lambda f: f.stat().st_mtime, reverse=True)
    for f in old[keep:]:
        f.unlink(missing_ok=True)


def sources(kills):
    unique = {}
    for k in kills:
        for s in k.sources:
            unique.setdefault(s.clip_id,s)
    return list(unique.values())


def source_for(kills, clip_id):
    return next(s for s in sources(kills) if s.clip_id==clip_id)


def window(path, start, seconds, mode='normal', *, fps=30):
    probe = media.probe_clip(path)
    speeds = {'normal':[1.], 'slow':[.5], 'fast':[2.], 'velocity':[1.5,.5,.5,1.5]}
    if mode not in speeds:
        raise ValueError('Unknown audio preview speed.')
    rates = speeds[mode]
    seconds, start = float(seconds),float(start)
    if not np.isfinite(seconds) or not np.isfinite(start) or not 1<=seconds<=12 or not 0<=start<probe['duration']-.5:
        raise ValueError('Choose a valid source start and 1–12 second preview.')
    seconds = min(seconds,(probe['duration']-start)/np.mean(rates))
    frames = int(seconds*fps)
    seconds = frames/fps
    pieces, pos = [],start
    for i,rate in enumerate(rates):
        a,b = i*seconds/len(rates),(i+1)*seconds/len(rates)
        pieces.append(Piece('normal' if rate==1 else 'ramp',pos,pos+(b-a)*rate,a,b))
        pos += (b-a)*rate
    t = seconds/2
    p = next(p for p in pieces if p.out_start<=t<=p.out_end)
    source_impact = p.src_start+(t-p.out_start)*p.speed
    seg = Segment(0,{'kill_times':[source_impact]},str(path),probe['duration'],0,frames,round(t*fps),
                  pieces=pieces,events=[{'t':t,'anchor':True,'streak':1}])
    return seg,probe


def create(kills, body, settings):
    opts = render.RenderOptions.from_dict(body)
    solo = body.get('solo','mix')
    if solo not in ('mix','game','discord','mic','music','sfx','combined'):
        raise ValueError('Unknown solo track.')
    if solo!='mix':
        opts.audio = {r:r==solo for r in ('game','discord','mic','music','sfx','combined')}
    src = source_for(kills,body['clip_id'])
    seg,probe = window(src.video_path,body.get('start',0),body.get('seconds',8),body.get('speed','normal'))
    preset = render.effective_preset(opts)
    p = processor.plan_segment(seg,preset['effects'],{**preset['speed'],'ease_s':0},fps=30,
                            src_w=probe['width'],src_h=probe['height'],src_fps=probe['fps'])
    buses,phrases = processor.render_audio_buses(p,src.video_path,render._audio_inputs(probe,opts,preset['audio']),
                                               preset['audio'].get('slowmo_audio','varispeed'))
    ident = uuid.uuid4().hex[:12]
    wav = cache_dir(settings,'audio_preview')/(ident+'.wav')
    sf.write(str(wav),np.concatenate([buses[r] for r in processor.AUDIO_ROLES],axis=1),48000,subtype='FLOAT')
    wav.with_suffix('.routing.json').write_text(json.dumps({'voices':phrases}),encoding='utf-8')
    tl = Timeline(30,probe['width'],probe['height'],seg.frames,
                  {'path':opts.music_path,'start':opts.music_start or 0},[seg],[],[],[])
    try:
        mixed,stats = render.mix_timeline(tl,opts,preset,{0:(Path(),wav)})
        dest = resolve_dir(settings,'output_dir')/('audio_preview_'+ident+'.wav')
        sf.write(str(dest),mixed,48000,subtype='PCM_24')
        _prune(dest.parent)
    finally:
        wav.unlink(missing_ok=True)
        wav.with_suffix('.routing.json').unlink(missing_ok=True)
    status = media.audio_status(probe)
    if solo in ('game','discord','mic') and solo not in status['available']:
        status['warnings'].append(f'{solo} is unavailable in this recording; solo output is silent.')
    return {'file':dest.name,'audio':stats,'availability':status}


def montage(body, settings):
    opts = render.RenderOptions.from_dict(body)
    # Match final planning FPS and handles, without rendering any video or recording history.
    opts.mode = 'final'
    planned = render.plan(opts,settings=settings)
    tl,preset = planned['timeline'],planned['preset']
    folder = cache_dir(settings,'audio_preview')
    ident = uuid.uuid4().hex[:12]
    results = {}
    try:
        for seg in tl.segments:
            probe = media.probe_clip(seg.video_path)
            p = processor.plan_segment(seg,preset['effects'],preset['speed'],fps=tl.fps,
                        src_w=probe['width'],src_h=probe['height'],src_fps=probe['fps'],
                        beats=[b for b,_ in seg.beats],beat_energy=[e for _,e in seg.beats])
            inputs = render._audio_inputs(probe,opts,preset['audio'])
            buses,phrases = processor.render_audio_buses(p,seg.video_path,inputs,
                preset['audio'].get('slowmo_audio','varispeed'),(seg.head/tl.fps,(seg.frames-seg.tail)/tl.fps),
                l_cut_s=preset['audio'].get('voice_l_cut_s',0.5))
            wav = folder/(ident+'_'+str(seg.index)+'.wav')
            sf.write(str(wav),np.concatenate([buses[r] for r in processor.AUDIO_ROLES],axis=1),48000,subtype='FLOAT')
            results[seg.index] = (Path(),wav)
            wav.with_suffix('.routing.json').write_text(json.dumps({'voices':phrases,'inputs':inputs}),encoding='utf-8')
        mixed,stats = render.mix_timeline(tl,opts,preset,results)
        dest = resolve_dir(settings,'output_dir')/('audio_montage_'+ident+'.wav')
        sf.write(str(dest),mixed,48000,subtype='PCM_24')
        _prune(dest.parent)
    finally:
        for _,wav in results.values():
            wav.unlink(missing_ok=True)
            wav.with_suffix('.routing.json').unlink(missing_ok=True)
    warnings = sorted({w for r in stats['routing'] for w in r['tracks']['warnings']})
    return {'file':dest.name,'audio':stats,'availability':{'warnings':warnings}}
