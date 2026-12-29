#!/usr/bin/env python3
"""Phase 4/5 precompute extracted from bd_shrink.sh."""
import json
import os
import sys


def fps_float(frac):
    """Convert ffprobe framerate fraction (e.g. '24000/1001') to float for
    tsMuxeR. tsMuxeR uses atof() which stops at '/' so '24000/1001' becomes 24000.
    """
    if '/' in str(frac):
        try:
            a, b = frac.split('/')
            return round(float(a) / float(b), 3)
        except Exception:
            return 23.976
    try:
        return float(frac)
    except Exception:
        return 23.976


def precompute(inventory_file, budget_file, classify_file, work_dir, clips_dir):
    with open(inventory_file, encoding='utf-8') as f:
        data = json.load(f)
    with open(budget_file, encoding='utf-8') as f:
        budget = json.load(f)
    with open(classify_file, encoding='utf-8') as f:
        classify = json.load(f)
    base = int(budget['main_bitrate'])

    # --- Phase 4: clip metadata ---
    with open(os.path.join(work_dir, '.clip_precompute.txt'), 'w', encoding='utf-8') as f:
        for cid, c in data.get('clips', {}).items():
            aud = len(c.get('audio', []))
            sub = len(c.get('subtitles', []))
            if c.get('video'):
                vs = c['video'][0]
                h = vs.get('height', 1080) or 1080
                w = vs.get('width', 1920) or 1920
            else:
                h = 0
                w = 0
            f.write(f'{cid}|{aud}|{sub}|{h}|{w}\n')

    # --- Phase 4: budget values ---
    with open(os.path.join(work_dir, '.budget_values.txt'), 'w', encoding='utf-8') as f:
        # Pre-budget values; encode.py rewrites this file after final measurement.
        maxrate = int(budget.get('main_maxrate', min(int(base * 1.1), 40000000)))
        bufsize = int(budget.get('main_bufsize', min(int(base * 1.5), 30000000)))
        f.write(f'{base}\n{maxrate}\n{bufsize}\n')

    # --- Phase 4: extras clips ---
    with open(os.path.join(work_dir, '.extras_clips.txt'), 'w', encoding='utf-8') as f:
        for cid, cd in budget['extras_details'].items():
            if cd['will_reencode']:
                f.write(f'{cid}\n')

    # --- Phase 4: main clips + Phase 5 data ---
    main_clips = []
    for pl_name in classify['main_movie']:
        pd = classify['details'].get(pl_name, {})
        for c in pd.get('clips', []):
            if c not in main_clips:
                main_clips.append(c)

    with open(os.path.join(work_dir, '.main_clips.txt'), 'w', encoding='utf-8') as f:
        for cid in main_clips:
            f.write(f'{cid}\n')

    # --- Phase 5: main playlist name ---
    main_pl_name = classify['main_movie'][0] if classify['main_movie'] else ''
    with open(os.path.join(work_dir, '.main_playlist.txt'), 'w', encoding='utf-8') as f:
        f.write(f'{main_pl_name}\n')

    # --- Phase 5: chapter timestamps ---
    pl = data['playlists'].get(main_pl_name, {})
    ct = pl.get('chapter_times', [])
    seen = {0}
    chapters = ['00:00:00']
    for t in ct:
        h, m, s = int(t//3600), int((t%3600)//60), int(t%60)
        ch = f'{h:02d}:{m:02d}:{s:02d}'
        if t not in seen:
            chapters.append(ch)
            seen.add(t)
    with open(os.path.join(work_dir, '.main_chapters.txt'), 'w', encoding='utf-8') as f:
        f.write(';'.join(chapters) + '\n')

    # --- Phase 5: FPS of all clips (surgical mode needs per-clip FPS) ---
    with open(os.path.join(work_dir, '.clip_fps.txt'), 'w', encoding='utf-8') as f:
        for cid in data.get('clips', {}):
            fps = '24000/1001'
            clip_json = os.path.join(clips_dir, f'{cid}.json')
            try:
                with open(clip_json, encoding='utf-8') as cf:
                    d = json.load(cf)
                for s in d.get('streams', []):
                    if s.get('codec_type') == 'video':
                        fps = s.get('r_frame_rate', '24000/1001')
                        break
            except Exception:
                pass
            f.write(f'{cid}|{fps_float(fps)}\n')

    # --- Phase 5: main FPS (from first main clip) ---
    main_fps = '24000/1001'
    if main_clips:
        first_cid = main_clips[0]
        clip_json = os.path.join(clips_dir, f'{first_cid}.json')
        try:
            with open(clip_json, encoding='utf-8') as cf:
                d = json.load(cf)
            for s in d.get('streams', []):
                if s.get('codec_type') == 'video':
                    main_fps = s.get('r_frame_rate', '24000/1001')
                    break
        except Exception:
            pass
    with open(os.path.join(work_dir, '.main_fps.txt'), 'w', encoding='utf-8') as f:
        f.write(f'{fps_float(main_fps)}\n')

    # --- Phase 5: all clip IDs (surgical mode needs the full list) ---
    with open(os.path.join(work_dir, '.all_clips.txt'), 'w', encoding='utf-8') as f:
        for cid in sorted(data.get('clips', {}).keys()):
            f.write(f'{cid}\n')

    # --- Phase 5: main clip count, max audio, max subtitle ---
    with open(os.path.join(work_dir, '.main_counts.txt'), 'w', encoding='utf-8') as f:
        f.write(f'{len(main_clips)}\n')
        f.write('0\n0\n')  # placeholder, recalculated in Phase 5 after encoding


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    precompute(*argv[:5])


if __name__ == '__main__':
    main()
