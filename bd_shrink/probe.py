#!/usr/bin/env python3
"""ffprobe / inventory helpers extracted from bd_shrink.sh."""
import json
import os
import subprocess
import sys


def make_mkv_playlists(source):
    """Synthetic playlists.json for a single video file."""
    r = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
         '-of', 'default=noprint_wrappers=1:nokey=1', source],
        capture_output=True, text=True, timeout=30)
    dur = float(r.stdout.strip()) if r.stdout.strip() else 0
    return {
        '00000.mpls': {
            'playitems': [{'clip': '00000', 'codec': 'H.264', 'in_time': 0,
                           'out_time': int(dur * 45000), 'duration': dur}],
            'subpaths': 0,
            'duration': dur,
            'chapters': 1,
            'chapter_times': [0],
        }
    }


def list_clips(work_dir):
    with open(os.path.join(work_dir, 'playlists.json'), encoding='utf-8') as f:
        data = json.load(f)
    clips = set()
    for pl in data.values():
        for item in pl['playitems']:
            clips.add(item['clip'])
    return sorted(clips)


def _probe_file(path):
    r = subprocess.run(
        ['ffprobe', '-v', 'error',
         '-show_entries', 'stream=index,codec_type,codec_name,width,height,duration,r_frame_rate,channels,channel_layout,sample_rate,bit_rate',
         '-show_entries', 'format=size,duration,bit_rate',
         '-of', 'json', path],
        capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout) if r.stdout else {'streams': [], 'format': {}}


def probe_mkv(source, clips_dir):
    data = _probe_file(source)
    with open(os.path.join(clips_dir, '00000.json'), 'w', encoding='utf-8') as f:
        json.dump(data, f)


def probe_bdmv(source, clips_dir):
    # Read playlists to get clip IDs
    with open(os.path.join(os.path.dirname(clips_dir), 'playlists.json'), encoding='utf-8') as f:
        playlists = json.load(f)
    all_clips = set()
    for pl in playlists.values():
        for item in pl['playitems']:
            all_clips.add(item['clip'])

    for clip in sorted(all_clips):
        clip_path = os.path.join(source, 'STREAM', f'{clip}.m2ts')
        out_path = os.path.join(clips_dir, f'{clip}.json')
        if not os.path.exists(clip_path):
            continue
        try:
            data = _probe_file(clip_path)
        except Exception:
            data = {'streams': [], 'format': {}}
        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump(data, f)


def build_inventory(work_dir, clips_dir):
    with open(os.path.join(work_dir, 'playlists.json'), encoding='utf-8') as f:
        playlists = json.load(f)

    # Summarize each unique clip
    clip_summaries = {}
    for clip_name in sorted(os.listdir(clips_dir)):
        if not clip_name.endswith('.json'):
            continue
        clip_id = clip_name[:-len('.json')]
        path = os.path.join(clips_dir, clip_name)
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            clip_summaries[clip_id] = {'error': 'failed to parse ffprobe output'}
            continue

        streams = data.get('streams', [])
        fmt = data.get('format', {})

        video_streams = []
        audio_streams = []
        subtitle_streams = []

        for s in streams:
            ct = s.get('codec_type', 'unknown')
            if ct == 'video':
                video_streams.append({
                    'codec': s.get('codec_name', '?'),
                    'width': s.get('width'),
                    'height': s.get('height'),
                    'fps': s.get('r_frame_rate', '?'),
                    'duration': float(s.get('duration', 0) or 0),
                    'bit_rate': int(s.get('bit_rate', 0) or 0),
                })
            elif ct == 'audio':
                audio_streams.append({
                    'codec': s.get('codec_name', '?'),
                    'channels': s.get('channels', 0),
                    'layout': s.get('channel_layout', '?'),
                    'sample_rate': int(s.get('sample_rate', 0) or 0),
                    'bit_rate': int(s.get('bit_rate', 0) or 0),
                    'duration': float(s.get('duration', 0) or 0),
                })
            elif ct == 'subtitle':
                subtitle_streams.append({
                    'codec': s.get('codec_name', '?'),
                    'width': s.get('width'),
                    'height': s.get('height'),
                })

        clip_size = int(fmt.get('size', 0) or 0)
        clip_duration = float(fmt.get('duration', 0) or 0)
        if clip_duration == 0 and video_streams:
            clip_duration = video_streams[0].get('duration', 0)

        clip_summaries[clip_id] = {
            'size_bytes': clip_size,
            'size_mb': round(clip_size / 1048576, 1),
            'duration_sec': round(clip_duration, 1),
            'video': video_streams,
            'audio': audio_streams,
            'subtitles': subtitle_streams,
        }

    # Combine into full inventory
    inventory = {
        'playlists': {},
        'clips': clip_summaries,
    }

    for pl_name, pl_data in playlists.items():
        # Deduplicate clips while preserving order
        playlist_clips = list(dict.fromkeys(item['clip'] for item in pl_data['playitems']))
        summary = {
            'filename': pl_name,
            'duration': round(pl_data['duration'], 1),
            'chapters': pl_data['chapters'],
            'chapter_times': pl_data.get('chapter_times', []),
            'subpaths': pl_data['subpaths'],
            'clips': playlist_clips,
            'total_clip_dur': round(sum(item['duration'] for item in pl_data['playitems']), 1),
            'playlist_type': pl_data.get('playlist_type', 0),
        }
        # Calculate total size from unique clips
        total_size = 0
        seen_clips = set()
        for item in pl_data['playitems']:
            cid = item['clip']
            if cid in seen_clips:
                continue
            seen_clips.add(cid)
            if cid in clip_summaries:
                total_size += clip_summaries[cid].get('size_bytes', 0)
        summary['total_size_mb'] = round(total_size / 1048576, 1)
        inventory['playlists'][pl_name] = summary

    # Total disc size
    disc_size = sum(c.get('size_bytes', 0) for c in clip_summaries.values())
    inventory['disc_size_gb'] = round(disc_size / 1073741824, 2)
    inventory['disc_size_mb'] = round(disc_size / 1048576, 1)
    return inventory


def inventory_summary(inventory_file):
    with open(inventory_file, encoding='utf-8') as f:
        d = json.load(f)
    return (f"{d['disc_size_gb']} GB, {len(d['clips'])} clips, "
            f"{len(d['playlists'])} playlists")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit('usage: probe.py <mkv-playlists|list-clips|probe-mkv|probe-bdmv|inventory|summary> ...')
    cmd, rest = argv[0], argv[1:]
    if cmd == 'mkv-playlists':
        print(json.dumps(make_mkv_playlists(rest[0]), indent=2))
    elif cmd == 'list-clips':
        for clip in list_clips(rest[0]):
            print(clip)
    elif cmd == 'probe-mkv':
        probe_mkv(rest[0], rest[1])
    elif cmd == 'probe-bdmv':
        probe_bdmv(rest[0], rest[1])
    elif cmd == 'inventory':
        print(json.dumps(build_inventory(rest[0], rest[1]), indent=2))
    elif cmd == 'summary':
        print(inventory_summary(rest[0]))
    else:
        raise SystemExit(f'unknown command: {cmd}')


if __name__ == '__main__':
    main()
