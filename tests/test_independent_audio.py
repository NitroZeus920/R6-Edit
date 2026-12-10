import json
from types import SimpleNamespace
import numpy as np
import pytest
from r6montage import audio_mix, media, render, voice
from r6montage.fx import processor
from r6montage.fx.timemap import TimeMap

SR = audio_mix.SR


def tone(freq=240, seconds=4):
    t = np.arange(round(seconds*SR))/SR
    y = np.sin(2*np.pi*freq*t).astype(np.float32)*.08
    y *= ((t>.5)&(t<1.6))
    return np.repeat(y[:,None],2,axis=1)


def test_medal_name_metadata_and_reordered_mapping(tmp_path,monkeypatch):
    path = tmp_path/'clip.mp4';path.write_bytes(b'local fixture')
    monkeypatch.setattr(media,'cache_dir',lambda *args:tmp_path)
    streams = [{'codec_type':'video','width':1920,'height':1080,'avg_frame_rate':'30/1'}]
    for i,name in enumerate(['Microphone','All Audio','Discord','RainbowSix','MedalEncoder']):
        streams.append({'codec_type':'audio','index':i+1,'channels':2,'tags':{'handler_name':'SoundHandler','name':name}})
    monkeypatch.setattr(media.tools,'probe',lambda p:{'streams':streams,'format':{'duration':'5'}})
    probe = media.probe_clip(path)
    opts = render.RenderOptions('',audio={'game':True,'discord':True,'mic':True,'combined':True})
    routing = render._audio_inputs(probe,opts,{})
    assert {(t['role'],t['audio_index']) for t in routing}=={('game',3),('discord',2),('mic',0)}
    assert len({t['audio_index'] for t in routing})==3
    for role in ('game','discord','mic'):
        isolated = render._audio_inputs(probe,render.RenderOptions('',audio={role:True}),{})
        assert len(isolated)==1 and isolated[0]['role']==role


def test_combined_only_requires_explicit_opt_in():
    probe={'audio':[{'role':'mixed','audio_index':0,'stream_index':1,'title':'All Audio'}]}
    assert render._audio_inputs(probe,render.RenderOptions(''),{})==[]
    assert media.audio_status(probe)['warnings']
    assert render._audio_inputs(probe,render.RenderOptions('',audio={'combined':True}),{})[0]['role']=='combined'
    assert media.classify_track('SoundHandler')=='unknown'


@pytest.mark.parametrize('rate',[.5,2.])
def test_voice_samples_and_duration_are_unchanged_under_speed_ramps(rate):
    raw=tone(seconds=6)
    t=np.linspace(0,6/rate,1000);s=t*rate
    tm=TimeMap(t,s,np.full_like(t,rate),2,2*rate,6/rate)
    result, report=voice.natural_voice(raw,0,tm,round(6/rate*SR),(0,6/rate))
    placed=[p for p in report if p['status']=='placed']
    assert len(placed)==1
    p=placed[0]
    assert abs((p['output_end']-p['output_start'])-(p['source_end']-p['source_start']))<1/SR
    a,b=round(p['source_start']*SR),round(p['source_end']*SR)
    dst=round(p['output_start']*SR)
    # Exact waveform equality inside the short fades, stronger than a pitch estimate.
    np.testing.assert_array_equal(result[dst+1000:dst+b-a-1000],raw[a+1000:b-1000])


def test_voice_omits_long_phrase_instead_of_accelerating():
    x=tone(seconds=4);x[round(.5*SR):round(3.5*SR)]=.1
    t=np.linspace(0,1,1000);tm=TimeMap(t,t*4,np.full_like(t,4),.5,2,1)
    out,report=voice.natural_voice(x,0,tm,SR,(0,1))
    assert not np.any(out) and any(p['status']=='omitted_no_room' for p in report)


def test_game_transient_follows_picture_time_map(monkeypatch):
    raw=np.zeros((4*SR,2),np.float32);raw[2*SR]=1
    monkeypatch.setattr(processor,'_decode_audio',lambda *args:raw)
    t=np.linspace(0,4,4001);tm=TimeMap(t,.5*t,np.full_like(t,.5),2,1,4)
    plan=SimpleNamespace(frames=120,fps=30,s0=.1,span=4,tm=tm)
    # decode starts at zero; source 2 seconds is shown at output 4 seconds (end excluded).
    raw[:]=0;raw[SR]=1
    game=processor.render_audio(plan,'fixture',[{'audio_index':1,'role':'game'}],'varispeed')
    assert abs(np.argmax(game[:,0])/SR-2)<1/SR


def test_bus_mute_and_volume_are_not_undone_by_mastering():
    x=tone();zero=np.zeros_like(x)
    kwargs={'buses':{'game':x,'discord':x},'music':zero,'kill_times':[],'cfg':{},'duck_voice':False,'duck_gunshots':False}
    muted,_=audio_mix.mix_tracks(**kwargs,enabled={'game':False,'discord':False,'music':False})
    assert np.count_nonzero(muted)==0
    full,_=audio_mix.mix_tracks(**kwargs,enabled={'game':True,'music':False})
    half,_=audio_mix.mix_tracks(**kwargs,enabled={'game':True,'music':False},volumes={'game':.5})
    np.testing.assert_allclose(half,full*.5,atol=1e-7)
    zero_volume,_=audio_mix.mix_tracks(**kwargs,enabled={'game':True,'music':False},volumes={'game':0})
    assert not np.any(zero_volume)


def test_music_ducks_on_stereo_voice_power():
    t=np.arange(4*SR)/SR
    song=np.repeat((.1*np.sin(2*np.pi*1000*t))[:,None],2,axis=1)
    speech=tone(240);speech[:,1]*=-1  # mean-channel detector would cancel this voice.
    args=({'discord':speech},song,[],{}, {'music':True,'discord':True},{'music':.3,'discord':.3})
    plain,_=audio_mix.mix_tracks(*args,duck_voice=False,duck_gunshots=False)
    ducked,_=audio_mix.mix_tracks(*args,duck_voice=True,duck_gunshots=False)
    # Average cancels the anti-phase voice, isolating music for measurement.
    sl=slice(SR,round(1.4*SR))
    assert np.sqrt(np.mean(ducked[sl].mean(axis=1)**2)) < .6*np.sqrt(np.mean(plain[sl].mean(axis=1)**2))


def test_bad_volumes_rejected():
    for v in (float('nan'),-1,2.5):
        with pytest.raises(ValueError):
            render.RenderOptions.from_dict({'music_path':'x','audio_volumes':{'mic':v}})


def test_actual_ffmpeg_streams_do_not_leak_into_isolated_exports(tmp_path):
    from r6montage import tools,audio_preview,config
    import soundfile as sf
    try:
        ffmpeg=tools.ffmpeg()
    except tools.ToolError:
        pytest.skip('Local FFmpeg is unavailable')
    names=['Discord','All Audio','Microphone','RainbowSix']
    freqs=[440,1320,880,220]
    inputs=[]
    for i,freq in enumerate(freqs):
        wav=tmp_path/f'{i}.wav';sf.write(wav,tone(freq,3),SR,subtype='FLOAT');inputs+=['-i',str(wav)]
    source=tmp_path/'reordered.mkv'
    command=[ffmpeg,'-v','error','-f','lavfi','-i','color=size=320x180:rate=30:duration=3',*inputs,'-map','0:v']
    for i,name in enumerate(names):
        command+=['-map',f'{i+1}:a','-metadata:s:a:'+str(i),'title='+name]
    tools.run(command+['-c:v','ffv1','-c:a','pcm_f32le',str(source)])
    probe=media.probe_clip(source)
    seg,_=audio_preview.window(source,0,3)
    preset=config.load_preset('competitive_highlights')
    p=processor.plan_segment(seg,preset['effects'],preset['speed'],fps=30,src_w=320,src_h=180)
    for role,frequency in [('game',220),('discord',440),('mic',880)]:
        routing=render._audio_inputs(probe,render.RenderOptions('',audio={role:True}),{})
        pcm=processor.render_audio(p,str(source),routing,'varispeed')
        assert np.any(pcm)
        out=tmp_path/(role+'.m4a');wav=tmp_path/(role+'_out.wav');sf.write(wav,pcm,SR,subtype='FLOAT')
        tools.run([ffmpeg,'-v','error','-i',str(wav),'-c:a','aac',str(out)])
        decoded=processor._decode_audio(str(out),0,0,3)
        spectrum=np.abs(np.fft.rfft(decoded[:,0]))
        bins=np.fft.rfftfreq(len(decoded),1/SR)
        assert abs(bins[np.argmax(spectrum)]-frequency)<1
        for other in freqs:
            if other!=frequency:
                assert spectrum[np.argmin(abs(bins-other))]<spectrum.max()*.01


def test_preview_mix_without_a_song_is_music_off(tmp_path):
    """A source-clip preview can be requested before a song is chosen; it must not try to decode ''."""
    import soundfile as sf
    from r6montage.timeline import Segment, Timeline
    n = audio_mix.SR
    buses = np.zeros((n, 8), np.float32)
    buses[:, 0:2] = .1 * np.sin(np.linspace(0, 400 * np.pi, n))[:, None]   # game bus only
    wav = tmp_path / 'seg.wav'
    sf.write(str(wav), buses, audio_mix.SR, subtype='FLOAT')
    seg = Segment(0, {}, str(tmp_path / 'missing.mp4'), 1., 0, 30, 15)
    tl = Timeline(30, 640, 360, 30, {'path': '', 'start': 0}, [seg], [], [], [])
    opts = render.RenderOptions('', audio={'game': True, 'music': True})
    preset = {'audio': {}}
    original = media.probe_clip
    media.probe_clip = lambda p, s=None: {'audio': [{'role': 'game', 'audio_index': 0, 'stream_index': 1}]}
    try:
        mixed, stats = render.mix_timeline(tl, opts, preset, {0: (None, wav)})
    finally:
        media.probe_clip = original
    assert len(mixed) == n and np.max(np.abs(mixed)) > .01


def test_audio_previews_are_pruned(tmp_path):
    import os, time
    from r6montage import audio_preview
    for i in range(8):
        f = tmp_path / f'audio_preview_{i}.wav'
        f.write_bytes(b'x')
        os.utime(f, (time.time() + i, time.time() + i))
    (tmp_path / 'my_montage.mp4').write_bytes(b'keep')
    audio_preview._prune(tmp_path, keep=5)
    assert sorted(p.name for p in tmp_path.glob('audio_preview_*')) == [f'audio_preview_{i}.wav' for i in range(3, 8)]
    assert (tmp_path / 'my_montage.mp4').is_file()


def _speech(on_s, off_s, seconds=4):
    """Tone burst between on_s and off_s: a stand-in for one spoken phrase."""
    t = np.arange(round(seconds*SR))/SR
    y = (np.sin(2*np.pi*240*t)*.08*((t > on_s) & (t < off_s))).astype(np.float32)
    return np.repeat(y[:, None], 2, axis=1)


def test_l_cut_lets_a_phrase_finish_after_the_cut_at_1x():
    # Shot shows source 0..2 s at 1x; the phrase runs 1.5..2.3 s, so it crosses the cut by ~0.3 s.
    raw = _speech(1.5, 2.3)
    t = np.linspace(0, 2, 500); tm = TimeMap(t, t, np.ones_like(t), 1, 1, 4)
    n = 2*SR
    out, report = voice.natural_voice(raw, 0, tm, n, (0, 2))
    assert not any(p['status'] == 'placed' for p in report)            # no allowance: omitted
    out, report = voice.natural_voice(raw, 0, tm, n, (0, 2), overhang_s=.5)
    assert len(out) == n + SR//2
    p = next(p for p in report if p['status'] == 'placed')
    assert 0 < p['l_cut_s'] <= .5
    a, b, dst = round(p['source_start']*SR), round(p['source_end']*SR), round(p['output_start']*SR)
    np.testing.assert_array_equal(out[dst+1000:dst+b-a-1000], raw[a+1000:b-1000])   # untouched, 1x


def _shot(index, start_s, phrases, seconds=2.):
    from r6montage.timeline import Segment
    seg = Segment(index, {}, 'x.mp4', 10., 0, round(seconds*30), 0)
    data = np.zeros((round((seconds+.5)*SR), 8), np.float32)
    voices = {'discord': []}
    for a, b in phrases:
        data[round(a*SR):round(b*SR), 2:4] = .1
        voices['discord'].append({'status': 'placed', 'output_start': a, 'output_end': b,
                                  'l_cut_s': round(max(0, b-seconds), 3)})
    return seg, data, voices


def test_l_cut_is_kept_only_when_the_next_shot_is_quiet(monkeypatch):
    from r6montage.timeline import Segment, Timeline
    monkeypatch.setattr(Segment, 'start_frame', property(lambda s: s.index*60), raising=False)
    opts = render.RenderOptions('', audio={'discord': True})
    tl = Timeline(30, 640, 360, 180, {'path': ''}, [], [], [], [])
    # Shot 0's phrase crosses its cut (2.0 s) to 2.3 s. Shot 1 is quiet until 0.6 s (= 2.6 s).
    quiet = [_shot(0, 0, [(1.6, 2.3)]), _shot(1, 2, [(.6, 1.0)]), _shot(2, 4, [])]
    render.resolve_l_cuts(tl, opts, quiet)
    assert quiet[0][2]['discord'][0]['status'] == 'placed' and quiet[0][1][round(2.2*SR), 2] == .1
    # Shot 1 speaks at 0.3 s (= 2.3 s): the L-cut would overlap it, so it is moved to end at the cut.
    busy = [_shot(0, 0, [(1.6, 2.3)]), _shot(1, 2, [(.3, 1.0)]), _shot(2, 4, [])]
    render.resolve_l_cuts(tl, opts, busy)
    p = busy[0][2]['discord'][0]
    assert p['status'] == 'placed' and p['l_cut_s'] == 0 and abs(p['output_end'] - 2.0) < 1e-3
    assert not np.any(busy[0][1][round(2.0*SR)+1:])                       # nothing left past the cut
    assert busy[1][2]['discord'][0]['status'] == 'placed'                 # the next shot keeps its line
    # The last shot has nothing after it: the phrase may not run past the end of the montage.
    last = [_shot(0, 0, [(1.6, 2.3)])]
    render.resolve_l_cuts(Timeline(30, 640, 360, 60, {'path': ''}, [], [], [], []), opts, last)
    assert last[0][2]['discord'][0]['output_end'] <= 2.0 + 1e-3
    # A phrase that is too long to move inside its shot is dropped completely.
    long = [_shot(0, 0, [(0.0, 2.3)], seconds=2.), _shot(1, 2, [(.2, 1.0)])]
    long[0][2]['discord'][0]['output_start'] = .0; long[0][1][:, 2] = 0; long[0][1][:round(2.3*SR), 2] = .1
    render.resolve_l_cuts(tl, opts, long)
    assert long[0][2]['discord'][0]['status'] == 'omitted_l_cut' and not np.any(long[0][1][:, 2])


def test_rejected_l_cut_moves_to_end_at_the_cut_when_there_is_room(monkeypatch):
    from r6montage.timeline import Segment, Timeline
    monkeypatch.setattr(Segment, 'start_frame', property(lambda s: s.index*60), raising=False)
    opts = render.RenderOptions('', audio={'discord': True})
    tl = Timeline(30, 640, 360, 180, {'path': ''}, [], [], [], [])
    shots = [_shot(0, 0, [(1.6, 2.3)]), _shot(1, 2, [(.3, 1.0)]), _shot(2, 4, [])]
    shots[0][1][round(1.6*SR):round(2.3*SR), 2] = np.linspace(-.1, .1, round(2.3*SR)-round(1.6*SR))
    original = shots[0][1][round(1.6*SR):round(2.3*SR), 2].copy()
    # Without a free gap before it the phrase cannot move (another line ends at 1.55 s): dropped.
    blocked = [_shot(0, 0, [(.9, 1.55), (1.6, 2.3)]), _shot(1, 2, [(.3, 1.0)]), _shot(2, 4, [])]
    render.resolve_l_cuts(tl, opts, blocked)
    assert blocked[0][2]['discord'][1]['status'] == 'omitted_l_cut'
    # With room, it ends exactly at the cut (2.0 s), shifted 0.3 s earlier, samples unchanged.
    render.resolve_l_cuts(tl, opts, shots)
    p = shots[0][2]['discord'][0]
    assert p['status'] == 'placed' and abs(p['output_end'] - 2.0) < 1e-3 and p['shifted_s'] == .3
    np.testing.assert_array_equal(shots[0][1][round(p['output_start']*SR):round(p['output_end']*SR), 2], original)
    assert not np.any(shots[0][1][round(2.0*SR)+1:, 2])
