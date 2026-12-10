"""Controlled local A/B: same kill, source time map, grade, geometry and game audio.

Only camera/light settings change; this is separate from full-edit samples.
No original recording or production history is modified.
"""
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from r6montage import config, lab, library, medal, media, render, selection, tools
from r6montage.fx import processor


def main():
    checkpoint = ROOT / 'work/v3/checkpoint/presets'
    base = json.loads((checkpoint / '_base.json').read_text(encoding='utf-8'))
    old = config.deep_merge(base, json.loads((checkpoint / 'aggressive_velocity.json').read_text(encoding='utf-8')))
    kills = library.build_kills(medal.load_clip_document())
    shot = max(selection.build_shots(kills, 2.), key=lambda s:(s.streak, s.anchor.headshot))
    seg = lab.build_segment(shot, old, fps=30, energy=.9, drop=True)
    probe = media.probe_clip(seg.video_path)
    encoder = tools.pick_encoder()
    work = ROOT / 'work/v3/impact_compare'
    work.mkdir(parents=True, exist_ok=True)
    report = {}
    for label, style in [('before', old), ('after', config.load_preset('clean_velocity'))]:
        preset = copy.deepcopy(old)
        preset['effects'] = copy.deepcopy(style['effects'])
        # The comparison retains the exact baseline speed curve, grade and framing.
        plan = processor.plan_segment(seg, preset['effects'], old['speed'], fps=30,
                                      src_w=probe['width'], src_h=probe['height'], src_fps=probe['fps'])
        vid, wav = work / (label + '.mp4'), work / (label + '.wav')
        result = processor.render_segment(seg, plan, preset=preset, src_w=probe['width'], src_h=probe['height'],
                                          out_w=1280, out_h=720, vertical_mode='fit_blur', encoder=encoder,
                                          quality='intermediate', audio_inputs=render._audio_inputs(probe,render.RenderOptions(''),old['audio']),
                                          video_out=vid, audio_out=wav, work=work)
        dest = ROOT / 'output' / f'v3_impact_{label}_fixed.mp4'
        if dest.exists():
            raise FileExistsError(dest)
        tools.run([tools.ffmpeg(),'-v','error','-i',str(vid),'-i',str(wav),'-c:v','copy','-c:a','aac',
                   '-b:a','192k','-movflags','+faststart',str(dest)])
        report[label] = {**result, 'file':dest.name, 'impact_s':plan.tm.t_impact,
                         'source_impact_s':plan.tm.s_impact, 'fired':plan.director.summary()}
    (ROOT / 'output/v3_fixed_impact_comparison.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8',errors='replace')
    main()
