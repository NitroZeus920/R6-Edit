r"""Local real-recording regression exports. Does not alter sources or clip history.

Run with .venv\Scripts\python.exe -B tools/audio_verification.py
Reports and rendered samples stay under ignored work/ and output/.
"""
import copy
import json
import sys
from pathlib import Path
import numpy as np
import soundfile as sf

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from r6montage import audio_mix, audio_preview, config, library, media, medal, render, tools, validate
from r6montage.fx import processor
from r6montage.timeline import Timeline


def main():
    settings=config.load_settings()
    kills=library.build_kills(medal.load_clip_document())
    # This local fixture contains measured Discord activity; ID is metadata, no media in Git.
    source=audio_preview.source_for(kills,'3b4c6227-2dbf-41b2-8a4b-21345469089d')
    folder=ROOT/'work/audio_audit';folder.mkdir(exist_ok=True)
    output=config.resolve_dir(settings,'output_dir')
    preset=config.load_preset('clean_velocity')
    for fx in preset['effects'].values():
        if isinstance(fx,dict):fx['enabled']=False
    all_on={'game':True,'discord':True,'mic':True,'music':True,'sfx':True,'combined':False}
    opts=render.RenderOptions(str(ROOT/'music/test_track_140bpm.wav'),audio=all_on)
    cases=[('game','normal',{'game':True}),('discord','normal',{'discord':True}),
           ('mic','normal_voice',{'mic':True}),('all','normal_voice',all_on),('silent','normal',{}),
           ('slow_discord','slow',{'discord':True}),('fast_discord','fast',{'discord':True}),
           ('velocity','velocity',{'game':True,'discord':True,'mic':True,'music':True}),
           ('music','normal',{'music':True}),('sfx','normal',{'sfx':True})]
    mode_results={}
    report={'source_clip_id':source.clip_id,'source_start':2.,'cases':{},'voices':{},'checks':{}}
    encoder=tools.pick_encoder()
    for mode in ('normal','slow','fast','velocity','normal_voice'):
        print('Rendering',mode,flush=True)
        # A second normal-speed window contains actual mic AND Discord activity.
        seg,probe=audio_preview.window(source.video_path,10 if mode=='normal_voice' else 2,8,
                                       'normal' if mode=='normal_voice' else mode)
        p=processor.plan_segment(seg,preset['effects'],{**preset['speed'],'ease_s':0},fps=30,
                        src_w=probe['width'],src_h=probe['height'],src_fps=probe['fps'])
        vid,wav=folder/(mode+'.mp4'),folder/(mode+'.wav')
        inputs=render._audio_inputs(probe,opts,preset['audio'])
        processor.render_segment(seg,p,preset=preset,src_w=probe['width'],src_h=probe['height'],
            out_w=960,out_h=540,vertical_mode='crop',encoder=encoder,quality='preview',
            audio_inputs=inputs,video_out=vid,audio_out=wav,work=folder,separate_audio=True)
        routing=json.loads(wav.with_suffix('.routing.json').read_text(encoding='utf-8'))
        report['voices'][mode]=routing
        data,_=sf.read(str(wav),dtype='float32',always_2d=True)
        # Inspect actual output phrase PCM against original decoded samples, excluding fades.
        voice_checks=[]
        a0=max(0.,float(p.tm.source_time(0))-.3)
        end=float(p.tm.source_time(seg.frames/30))+.3
        for role in ('discord','mic'):
            track=media.track_for(probe,role)
            raw=processor._decode_audio(source.video_path,track['audio_index'],a0,end-a0)
            bus=data[:,processor.AUDIO_ROLES.index(role)*2:processor.AUDIO_ROLES.index(role)*2+2]
            for phrase in routing['voices'][role]:
                if phrase['status']!='placed':continue
                a,b=round((phrase['source_start']-a0)*48000),round((phrase['source_end']-a0)*48000)
                dst=round(phrase['output_start']*48000);length=b-a
                x,y=raw[a+800:b-800],bus[dst+800:dst+length-800]
                err=float(np.max(np.abs(x-y))) if len(x) else 0.
                voice_checks.append({'role':role,'max_pcm_error':err,'source_samples':length,
                                     'output_samples':round((phrase['output_end']-phrase['output_start'])*48000)})
                assert err<1e-5 and length==round((phrase['output_end']-phrase['output_start'])*48000)
        if mode in ('slow','fast'):
            assert any(c['role']=='discord' for c in voice_checks),'No actual Discord phrase verified'
        if mode=='normal_voice':
            assert any(c['role']=='mic' for c in voice_checks),'No active mic phrase verified'
        report['checks'][mode]={'voice_pcm':voice_checks,'stream_mapping':inputs,
                                'source_speed_range':[float(p.tm.v.min()),float(p.tm.v.max())]}
        mode_results[mode]=(seg,p,vid,wav)
    for name,mode,enabled in cases:
        seg,p,vid,wav=mode_results[mode]
        opts.audio={r:enabled.get(r,False) for r in ('game','discord','mic','music','sfx','combined')}
        tl=Timeline(30,960,540,seg.frames,{'path':opts.music_path,'start':0},[seg],[],[],[])
        mix,stats=render.mix_timeline(tl,opts,preset,{0:(vid,wav)})
        audio=folder/(name+'_mix.wav');sf.write(str(audio),mix,48000,subtype='FLOAT')
        dest=output/('audio_test_v2_'+name+'.mp4')
        if dest.exists():raise FileExistsError(dest)
        tools.run([tools.ffmpeg(),'-v','error','-i',str(vid),'-i',str(audio),'-map','0:v:0','-map','1:a:0',
                   '-c:v','copy','-c:a','aac','-b:a','192k','-movflags','+faststart',str(dest)])
        decoded=processor._decode_audio(str(dest),0,0,tl.duration)
        validation=validate.validate(dest,width=960,height=540,fps=30,duration=tl.duration)
        assert validation['ok'],validation
        if name=='silent':assert np.count_nonzero(decoded)==0
        if name in ('game','discord','mic','music','sfx'):assert np.max(np.abs(decoded))>.001
        if name in ('game','discord','mic'):
            i=processor.AUDIO_ROLES.index(name)*2
            data,_=sf.read(str(wav),dtype='float32',always_2d=True)
            active=np.max(np.abs(data[:,i:i+2]),axis=1)>.0001
            # AAC may leak across boundaries by one frame, so check only the PCM mixer here.
            from scipy.ndimage import maximum_filter1d
            inactive=~maximum_filter1d(active,size=5000)
            assert not inactive.any() or float(np.max(np.abs(mix[inactive])))<1e-6
        report['cases'][name]={'file':dest.name,'validation':validation,'mix':stats,
                               'decoded_peak':float(np.max(np.abs(decoded)))}
        print('Verified',name,flush=True)
    (folder/'verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    # Public-to-local UI manifest contains file names and metrics, not original private paths.
    manifest=[{'label':k,'file':v['file'],'lufs':v['validation']['info'].get('lufs'),
               'peak':v['decoded_peak']} for k,v in report['cases'].items()]
    (output/'audio_tests.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print('All checks passed',flush=True)


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8',errors='replace')
    main()
