"""Local-only, reproducible montage samples; never changes the real usage history.

Run with the installed Python, optionally against a checkpoint's extracted source:
  python tools/v3_samples.py --root work/v3/checkpoint --preset aggressive_velocity --label before_velocity
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument('--preset', required=True)
    ap.add_argument('--label', required=True)
    ap.add_argument('--music', type=Path, required=True)
    ap.add_argument('--duration', type=float, default=30)
    ap.add_argument('--seed', type=int, default=7)
    ap.add_argument('--width', choices=['720p', '1080p'], default='720p')
    args = ap.parse_args()
    root = args.root.resolve()
    sys.path.insert(0, str(root))
    from r6montage import render, history, config
    project = Path(__file__).resolve().parent.parent
    out = project / 'output'
    scratch = project / 'work' / 'v3' / args.label
    scratch.mkdir(parents=True, exist_ok=True)
    settings = config.load_settings()
    settings.update(output_dir=str(scratch), cache_dir=str(scratch / 'cache'))
    # Independent sample outputs must never consume the user's production history.
    history.record = lambda *a, **k: None
    history.recent_kill_ids = lambda *a, **k: {}
    kwargs = dict(music_path=str(args.music.resolve()), preset=args.preset, duration=args.duration,
                  resolution=args.width, fps=30, avoid_used=False, effects={'overlays': False})
    if 'seed' in render.RenderOptions.__dataclass_fields__:
        kwargs['seed'] = args.seed
    opts = render.RenderOptions(**kwargs)
    last_stage = ['']
    def show(p):
        if p.message != last_stage[0]:
            print(f'{p.percent:.1f}% {p.message}', flush=True)
            last_stage[0] = p.message
    result = render.render(opts, render.Progress(show), settings)
    prefix = 'v3_' + ''.join(c for c in args.label if c.isalnum() or c in '_-')
    dest = out / (prefix + '.mp4')
    if dest.exists():
        raise FileExistsError(f'Preserving existing sample: {dest}')
    Path(result['output']).replace(dest)
    result.update(output=str(dest), sample=True, sample_label=args.label,
                  sample_preset=config.load_preset(args.preset))
    dest.with_suffix('.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({k:result[k] for k in ('output','render_seconds','duration','validation')},indent=2),flush=True)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    main()
