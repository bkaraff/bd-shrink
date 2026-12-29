#!/usr/bin/env python3
"""Space budget / bitrate calculation extracted from bd_shrink.sh."""
import json
import sys


def calculate_budget(inv, clf, target_gb, overhead_mb, extras_scale,
                     movie_only, no_extras, extras_audio_bitrate,
                     main_audio_bitrate, commentary_audio_bitrate):
    clips = inv['clips']

    target_bytes = target_gb * 1073741824
    overhead_bytes = overhead_mb * 1048576
    target_available = target_bytes - overhead_bytes

    main_pls = clf['main_movie']
    extras_pls = clf['extras']
    menu_pls = clf['menus']
    orphans = clf['orphans']

    # Collect all unique clips by category
    def clips_for_playlists(pl_list):
        result = set()
        for pl_name in pl_list:
            pd = clf['details'].get(pl_name, {})
            for c in pd.get('clips', []):
                result.add(c)
        return result

    main_clips = clips_for_playlists(main_pls)
    extras_clips = clips_for_playlists(extras_pls) - main_clips
    menu_clips = clips_for_playlists(menu_pls)
    extras_clips -= menu_clips  # never re-encode menu-adjacent clips

    # Menu clips: copy verbatim
    menu_size = sum(clips.get(c, {}).get('size_bytes', 0) for c in menu_clips)
    orphan_size = sum(clips.get(c, {}).get('size_bytes', 0) for c in orphans)
    total_menu_size = menu_size + orphan_size

    # Compute main movie original size for reporting
    main_original_size = sum(clips.get(c, {}).get('size_bytes', 0) for c in main_clips)

    # Estimate extras re-encoded size
    extras_reencoded_size = 0
    extras_original_size = 0
    extras_clip_details = {}
    for c in extras_clips:
        cs = clips.get(c, {})
        extras_original_size += cs.get('size_bytes', 0)
        dur = cs.get('duration_sec', 0)
        # Check if HD (1080p or 720p) vs already SD
        is_hd = False
        resolution = None
        for v in cs.get('video', []):
            h = v.get('height', 0) or 0
            w = v.get('width', 0) or 0
            if h > 576:  # PAL SD threshold
                is_hd = True
                resolution = f"{w}x{h}"

        # Audio is passthrough — estimate from source bitrates, not configured values
        total_audio_bitrate = 0
        for a in cs.get('audio', []):
            if a.get('codec_name', a.get('codec', '')) in ('mp3', 'mp3float', 'mp2', 'mp2float'):
                continue  # MPEG audio skipped, don't count
            rate = a.get('bit_rate', 0) or 0
            if rate == 0:
                codec = a.get('codec_name', a.get('codec', ''))
                rate = {'dts': 1509000, 'truehd': 2000000, 'eac3': 1536000,
                        'pcm_bluray': 4608000}.get(codec, 256000)
            total_audio_bitrate += rate

        if is_hd and dur > 0:
            # Estimate: 720p CRF 22 ~ 2-4 Mbps video
            est_video_bitrate = 3_000_000  # 3 Mbps conservative estimate
            est_size = dur * (est_video_bitrate + total_audio_bitrate) / 8
            extras_reencoded_size += est_size
        else:
            # Already small or SD, keep original
            extras_reencoded_size += cs.get('size_bytes', 0)

        extras_clip_details[c] = {
            'duration': dur,
            'original_mb': round(cs.get('size_bytes', 0) / 1048576, 1),
            'resolution': resolution,
            'is_hd': is_hd,
            'will_reencode': is_hd and dur > 0,
        }

    if no_extras:
        extras_reencoded_size = 0
        extras_original_size = 0
        extras_clip_details = {}

    # Available for main movie
    if movie_only:
        # Movie-only: all space goes to main movie
        available_for_main = target_available
    else:
        available_for_main = target_available - total_menu_size - extras_reencoded_size

    # Calculate main movie bitrate from the UNIQUE set of clips that will
    # actually be encoded. Summing per-playlist durations double-counts clips
    # shared between multiple main playlists (seamless branching / alternate
    # cuts) and produces a too-low bitrate, undersizing the output.
    if movie_only and main_pls:
        # Movie-only encodes only the first main playlist (largest by size).
        total_main_dur = clf['details'][main_pls[0]]['duration']
    else:
        total_main_dur = sum(clips.get(c, {}).get('duration_sec', 0) for c in main_clips)

    main_audio_size = 0
    main_audio_tracks = 0
    main_audio_count = 0  # Initialize to avoid NameError if duration is 0
    if total_main_dur > 0:
        # Use actual audio track count from the first main clip, capped at 8
        first_cid = next(iter(main_clips)) if main_clips else None
        first_clip = inv['clips'].get(first_cid, {}) if first_cid else {}
        # Audio is passthrough — estimate from source bitrates
        src_audio = first_clip.get('audio', [])
        main_audio_count = min(8, max(1, len(src_audio)))
        for i in range(main_audio_count):
            if i >= len(src_audio):
                break
            a = src_audio[i]
            if a.get('codec_name', a.get('codec', '')) in ('mp3', 'mp3float', 'mp2', 'mp2float'):
                continue  # MPEG audio skipped
            rate = a.get('bit_rate', 0) or 0
            if rate == 0:
                codec = a.get('codec_name', a.get('codec', ''))
                rate = {'dts': 1509000, 'truehd': 2000000, 'eac3': 1536000,
                        'pcm_bluray': 4608000}.get(codec, 640000)
            main_audio_size += int((rate * total_main_dur) / 8)
            if i > 0:
                main_audio_tracks += 1

    main_bitrate = 0
    if total_main_dur > 0:
        # Subtract audio overhead + 5% safety margin for x264 overshoot
        main_video_available = int((available_for_main - main_audio_size) * 0.95)
        main_bitrate = max(1000000, int((main_video_available * 8) / total_main_dur))

    return {
        'target_gb': target_gb,
        'target_bytes': target_bytes,
        'overhead_mb': overhead_mb,
        'available_bytes': int(available_for_main),
        'menu_size_mb': round(total_menu_size / 1048576, 1),
        'extras_original_mb': round(extras_original_size / 1048576, 1),
        'extras_estimated_mb': round(extras_reencoded_size / 1048576, 1),
        'main_original_mb': round(main_original_size / 1048576, 1),
        'main_available_mb': round(available_for_main / 1048576, 1),
        'main_bitrate': main_bitrate,
        'main_bitrate_mbps': round(main_bitrate / 1000000, 2),
        'main_duration_sec': total_main_dur,
        'main_duration_str': f"{int(total_main_dur//3600)}h{int((total_main_dur%3600)//60)}m",
        'main_audio_tracks': main_audio_count,
        'commentary_tracks': main_audio_tracks,
        'commentary_bitrate': int(commentary_audio_bitrate.replace('k', '')),
        'extras_details': extras_clip_details,
    }


def format_summary(b):
    return '\n'.join([
        f"  Target:            {b['target_gb']} GB",
        f"  Menu (passthru):   {b['menu_size_mb']} MB",
        f"  Extras original:   {b['extras_original_mb']} MB",
        f"  Extras estimated:  {b['extras_estimated_mb']} MB",
        f"  Main original:     {b['main_original_mb']} MB",
        f"  Main available:    {b['main_available_mb']} MB",
        f"  Main bitrate:      {b['main_bitrate_mbps']} Mbps",
        f"  Main duration:     {b['main_duration_str']}",
    ])


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit('usage: budget.py <budget|summary|available|mbps> ...')
    cmd, rest = argv[0], argv[1:]
    if cmd == 'budget':
        with open(rest[0], encoding='utf-8') as f:
            inv = json.load(f)
        with open(rest[1], encoding='utf-8') as f:
            clf = json.load(f)
        b = calculate_budget(
            inv, clf,
            target_gb=int(rest[2]),
            overhead_mb=int(rest[3]),
            extras_scale=rest[4],
            movie_only=rest[5] == 'True',
            no_extras=rest[6] == 'True',
            extras_audio_bitrate=rest[7],
            main_audio_bitrate=rest[8],
            commentary_audio_bitrate=rest[9],
        )
        print(json.dumps(b, indent=2))
    elif cmd == 'summary':
        with open(rest[0], encoding='utf-8') as f:
            print(format_summary(json.load(f)))
    elif cmd == 'available':
        with open(rest[0], encoding='utf-8') as f:
            print(json.load(f)['available_bytes'])
    elif cmd == 'mbps':
        print(round(int(rest[0]) / 1000000, 2))
    else:
        raise SystemExit(f'unknown command: {cmd}')


if __name__ == '__main__':
    main()
