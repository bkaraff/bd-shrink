#!/usr/bin/env python3
"""Encoding loop (Phase 4) extracted from bd_shrink.sh."""
import glob
import json
import os
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from bd_shrink.budget import (
    effective_audio_bitrate_bps,
    finalize_budget,
    format_summary,
    main_original_fits_budget,
    parse_bitrate_kbps,
)


def audio_ext(codec):
    """Return file extension for an audio codec (tsMuxeR-compatible)."""
    m = {'ac3': '.ac3', 'eac3': '.eac3', 'dts': '.dts',
         'truehd': '.thd',
         'pcm_bluray': '.wav', 'pcm_s16be': '.wav', 'pcm_s24be': '.wav',
         'pcm_s16le': '.wav', 'pcm_s24le': '.wav'}
    return m.get(codec, '.ac3')


def sub_ext(codec):
    if codec in ('subrip', 'srt', 'text'):
        return 'srt'
    return 'sup'


def sub_format(codec):
    if codec in ('subrip', 'srt', 'text'):
        return None  # no -f needed for SRT text
    return 'sup'


def _glob_size(pattern):
    return sum(os.path.getsize(p) for p in glob.glob(pattern) if os.path.isfile(p))


def measure_encoded_files(encode_dir, clip_ids, include_video=True):
    """Sum sizes of extracted/encoded elementary files for the given clips."""
    total = 0
    for cid in clip_ids:
        base = os.path.join(encode_dir, cid)
        if include_video:
            total += _glob_size(base + '_video.*')
        total += _glob_size(base + '_audio_*')
        total += _glob_size(base + '_sub_*')
    return total


def measure_stage_outputs(encode_dir, extras_clips, main_clips,
                          movie_only=False, no_extras=False):
    """Measure encoded extras and extracted main audio/subtitle files."""
    extras_elem = 0
    if not movie_only and not no_extras:
        extras_elem = measure_encoded_files(encode_dir, extras_clips, include_video=True)
    main_audio = 0
    main_sub = 0
    for cid in main_clips:
        base = os.path.join(encode_dir, cid)
        main_audio += _glob_size(base + '_audio_*')
        main_sub += _glob_size(base + '_sub_*')
    return {
        'extras_encoded_elementary_bytes': extras_elem,
        'main_audio_bytes': main_audio,
        'main_sub_bytes': main_sub,
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    _source = argv[0]
    src_dir = os.path.join(_source, 'STREAM')
    mkv_src = _source  # unused for BDMV input
    mkv_input = argv[1] == 'true'
    encode_dir = argv[2]
    work_dir = argv[3]
    clips_dir = argv[4]
    inventory_file = argv[5]
    bd_x264_opts = argv[6]
    main_preset = argv[7]
    main_bitrate = argv[8]
    main_maxrate = argv[9]
    main_bufsize = argv[10]
    main_audio_bitrate = argv[11]
    commentary_audio_bitrate = argv[12]
    extras_audio_bitrate = argv[13]
    extras_crf = argv[14]
    extras_scale = argv[15]
    extras_clips_str = argv[16]
    main_clips_str = argv[17]
    no_extras = argv[18] == 'true'
    movie_only = argv[19] == 'true'
    codec = argv[20]
    nice = int(argv[21])
    main_passes = int(argv[22])
    enc_lib = 'libx265' if codec == 'hevc' else 'libx264'
    video_ext = 'hevc' if codec == 'hevc' else 'h264'
    pass_prefix = 'x265' if codec == 'hevc' else 'x264'
    is_hevc = codec == 'hevc'

    def apply_nice(cmd):
        if nice > 0:
            return ['nice', '-n', str(nice)] + cmd
        return cmd

    def clip_source(clip):
        if mkv_input:
            return mkv_src
        return os.path.join(src_dir, '{}.m2ts'.format(clip))

    def get_sub_codecs(clip):
        """Return list of subtitle codec names (e.g. 'hdmv_pgs', 'subrip') for a clip."""
        cpath = os.path.join(clips_dir, '{}.json'.format(clip))
        if not os.path.isfile(cpath):
            return []
        try:
            with open(cpath, encoding='utf-8') as f:
                d = json.load(f)
            subs = []
            for s in d.get('streams', []):
                if s.get('codec_type') == 'subtitle':
                    subs.append(s.get('codec_name', '?'))
            return subs
        except Exception:
            return []

    def get_audio_streams(clip):
        """Return audio stream dicts (codec/bit_rate/channels) for a clip."""
        cpath = os.path.join(clips_dir, '{}.json'.format(clip))
        if not os.path.isfile(cpath):
            return []
        try:
            with open(cpath, encoding='utf-8') as f:
                d = json.load(f)
            streams = []
            for s in d.get('streams', []):
                if s.get('codec_type') == 'audio':
                    streams.append({
                        'codec': s.get('codec_name', '?'),
                        'bit_rate': int(s.get('bit_rate', 0) or 0),
                        'channels': int(s.get('channels', 0) or 0),
                    })
            return streams
        except Exception:
            return []

    def run_ff(cmd, out_file=None, pass_log_base=None):
        """Run ffmpeg via subprocess. Returns True on success, False on failure."""
        # Skip if output already exists (resumability)
        if out_file and os.path.isfile(out_file) and os.path.getsize(out_file) > 0:
            return True
        if pass_log_base:
            matches = glob.glob(pass_log_base + '*')
            if matches:
                return True
        cmd = apply_nice(cmd)
        try:
            r = subprocess.run(cmd, timeout=None, capture_output=False)
            if r.returncode == 0:
                return True
            if out_file and os.path.isfile(out_file) and os.path.getsize(out_file) > 0:
                return True
            if pass_log_base:
                matches = glob.glob(pass_log_base + '*')
                if matches:
                    return True
            return False
        except Exception as e:
            sys.stderr.write('  ffmpeg exception: {}\n'.format(e))
            return False

    def extract_audio(clip, src, src_aud, is_extra=False):
        audio_tracks = 0
        if src_aud > 0:
            audio_streams = get_audio_streams(clip)
            audio_args = ['ffmpeg', '-y', '-v', 'error', '-fflags', '+genpts', '-i', src]
            actual_audio_idx = 0
            track_exts = []
            for ai in range(src_aud):
                stream = audio_streams[ai] if ai < len(audio_streams) else {
                    'codec': '?', 'bit_rate': 0, 'channels': 0}
                acodec = stream.get('codec', '?')
                if acodec in ('mp3', 'mp3float', 'mp2', 'mp2float'):
                    sys.stderr.write('    skipping MPEG audio track {}\n'.format(ai))
                    continue
                if is_extra:
                    target_bps = extras_ab_bps
                    default_rate = 256000
                else:
                    target_bps = (main_ab_bps if actual_audio_idx == 0
                                  else commentary_ab_bps)
                    default_rate = 640000
                _, reencoded = effective_audio_bitrate_bps(
                    stream, target_bps, reencode_audio,
                    default_rate=default_rate)
                if reencoded:
                    ext = '.ac3'
                    out_path = os.path.join(
                        encode_dir,
                        '{}_audio_{}{}'.format(clip, actual_audio_idx, ext))
                    audio_args += ['-map', '0:a:{}'.format(ai),
                                   '-c:a', 'ac3', '-b:a', str(target_bps),
                                   '-ar', '48000']
                    channels = stream.get('channels', 0) or 0
                    if channels > 6:
                        audio_args += ['-ac', '6']
                    audio_args += ['-f', 'ac3', out_path]
                else:
                    ext = audio_ext(acodec)
                    out_path = os.path.join(
                        encode_dir,
                        '{}_audio_{}{}'.format(clip, actual_audio_idx, ext))
                    audio_args += ['-map', '0:a:{}'.format(ai), '-c:a', 'copy']
                    if acodec in ('truehd',):
                        audio_args += ['-f', 'truehd']
                    audio_args += [out_path]
                track_exts.append(ext)
                actual_audio_idx += 1
            first_audio = os.path.join(encode_dir, '{}_audio_0{}'.format(clip, track_exts[0])) if track_exts else None
            if actual_audio_idx > 0 and run_ff(audio_args, out_file=first_audio):
                audio_tracks = actual_audio_idx
                for ai in range(actual_audio_idx):
                    ext = track_exts[ai]
                    if not os.path.isfile(os.path.join(encode_dir, '{}_audio_{}{}'.format(clip, ai, ext))):
                        audio_tracks = 0
                        break
        return audio_tracks

    def extract_subtitles(clip, src, src_sub):
        sub_tracks = 0
        if src_sub > 0:
            sub_codecs = get_sub_codecs(clip)
            sb_args = ['ffmpeg', '-y', '-v', 'error', '-i', src]
            actual_sub_idx = 0
            for si in range(src_sub):
                scodec = sub_codecs[si] if si < len(sub_codecs) else 'hdmv_pgs'
                # Skip non-BD-compatible subtitle codecs (DVD/VobSub, etc.)
                if scodec in ('dvd_subtitle', 'dvdsub', 'dvd_sub', 'dvd'):
                    continue
                ext = sub_ext(scodec)
                fmt = sub_format(scodec)
                sb_args += ['-map', '0:s:{}'.format(si), '-c', 'copy']
                if fmt:
                    sb_args += ['-f', fmt]
                sb_args += [os.path.join(encode_dir, '{}_sub_{}.{}'.format(clip, actual_sub_idx, ext))]
                actual_sub_idx += 1
            if len(sb_args) > 6:  # have subtitle mappings beyond initial ffmpeg args
                if run_ff(sb_args):
                    sub_tracks = actual_sub_idx
        return sub_tracks

    # Parse clip lists
    extras_clips = [c.strip() for c in extras_clips_str.split('\n') if c.strip()]
    main_clips = [c.strip() for c in main_clips_str.split('\n') if c.strip()]

    # Read pre-computed clip metadata
    clip_data = {}
    with open('{}/.clip_precompute.txt'.format(work_dir), encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split('|')
            clip_data[parts[0]] = {'aud': int(parts[1]), 'sub': int(parts[2]),
                                   'h': int(parts[3]), 'w': int(parts[4])}

    pre_budget_path = os.path.join(work_dir, 'budget.json')
    classify_path = os.path.join(work_dir, 'classify.json')
    with open(pre_budget_path, encoding='utf-8') as f:
        pre_budget = json.load(f)
    with open(inventory_file, encoding='utf-8') as f:
        inventory = json.load(f)
    with open(classify_path, encoding='utf-8') as f:
        classify = json.load(f)

    reencode_audio = bool(pre_budget.get('reencode_audio', False))
    extras_ab_bps = parse_bitrate_kbps(extras_audio_bitrate) * 1000
    main_ab_bps = parse_bitrate_kbps(main_audio_bitrate) * 1000
    commentary_ab_bps = parse_bitrate_kbps(commentary_audio_bitrate) * 1000

    # --- Stage 1: encode extras ---
    total_clips = len(extras_clips) + len(main_clips)
    clip_idx = 0
    if not no_extras and not movie_only:
        for i, clip in enumerate(extras_clips):
            src = clip_source(clip)
            out_video = os.path.join(encode_dir, '{}_video.{}'.format(clip, video_ext))
            cd = clip_data.get(clip, {'aud': 0, 'sub': 0, 'h': 1080})
            src_aud, src_sub, src_height = cd['aud'], cd['sub'], cd['h']

            if src_height == 0:
                sys.stderr.write('  [{}/{}] Extra: {}.m2ts — skipping (no video stream)\n'.format(clip_idx + 1, total_clips, clip))
                continue

            clip_idx += 1
            sys.stderr.write('  [{}/{}] Extra: {}.m2ts\n'.format(clip_idx, total_clips, clip))

            audio_tracks = extract_audio(clip, src, src_aud, is_extra=True)
            sub_tracks = extract_subtitles(clip, src, src_sub)
            if audio_tracks == 0:
                sys.stderr.write('  (video-only)\n')

            # Video encoding
            video_filter = []
            if src_height > 720:
                video_filter = ['-vf', 'scale={}'.format(extras_scale)]

            x264_full_opts = 'bluray-compat=1:vbv-maxrate=12000:vbv-bufsize=12000'
            for attempt in range(3):
                cmd = ['ffmpeg', '-y', '-v', 'error', '-stats', '-i', src,
                       '-map', '0:v:0', '-c:v', enc_lib, '-preset', 'medium',
                       '-crf', str(extras_crf)] + video_filter
                if is_hevc:
                    cmd += ['-maxrate', '12000k', '-bufsize', '12000k', out_video]
                else:
                    cmd += ['-x264opts', x264_full_opts, out_video]
                if run_ff(cmd, out_file=out_video):
                    break
                if attempt < 2:
                    sys.stderr.write('    retry {}\n'.format(attempt + 1))

            if os.path.isfile(out_video) and os.path.getsize(out_video) > 0:
                sys.stderr.write('    done ({} audio, {} subtitle)\n'.format(audio_tracks, sub_tracks))

    extras_measured = measure_stage_outputs(
        encode_dir, extras_clips, [],
        movie_only=movie_only, no_extras=no_extras)
    keep_original_main = main_original_fits_budget(
        pre_budget, inventory, classify,
        extras_measured['extras_encoded_elementary_bytes'])
    if keep_original_main:
        sys.stderr.write(
            '  Original main movie fits target — skipping main re-encode '
            '(copying original clips).\n')

    # --- Stage 1: extract main audio/subtitles (before final budget) ---
    main_prepare = {}
    if main_clips and not keep_original_main:
        for clip in main_clips:
            src = clip_source(clip)
            cd = clip_data.get(clip, {'aud': 0, 'sub': 0, 'h': 1080})
            src_aud, src_sub = cd['aud'], cd['sub']

            if cd['h'] == 0:
                sys.stderr.write('  [{}/{}] Main: {}.m2ts — skipping (no video stream)\n'.format(clip_idx + 1, total_clips, clip))
                continue

            clip_idx += 1
            sys.stderr.write('  [{}/{}] Main: {}.m2ts\n'.format(clip_idx, total_clips, clip))
            audio_tracks = extract_audio(clip, src, src_aud, is_extra=False)
            sub_tracks = extract_subtitles(clip, src, src_sub)
            if audio_tracks == 0:
                sys.stderr.write('  (video-only)\n')
            main_prepare[clip] = {
                'audio_tracks': audio_tracks,
                'sub_tracks': sub_tracks,
            }

    # --- Stage 2: measure extracted/encoded files and finalize main bitrate ---
    measured = measure_stage_outputs(
        encode_dir, extras_clips, main_clips,
        movie_only=movie_only, no_extras=no_extras)
    final_budget = finalize_budget(
        pre_budget, inventory, classify, measured,
        keep_original_main=keep_original_main)
    with open(pre_budget_path, 'w', encoding='utf-8') as f:
        json.dump(final_budget, f, indent=2)
    with open(os.path.join(work_dir, '.budget_values.txt'), 'w', encoding='utf-8') as f:
        f.write(f"{final_budget['main_bitrate']}\n"
                f"{final_budget['main_maxrate']}\n"
                f"{final_budget['main_bufsize']}\n")

    sys.stderr.write('\n  Final measured budget:\n')
    for line in format_summary(final_budget).splitlines():
        sys.stderr.write('  ' + line + '\n')
    sys.stderr.write('\n')

    main_bitrate = str(final_budget['main_bitrate'])
    main_maxrate = str(final_budget['main_maxrate'])
    main_bufsize = str(final_budget['main_bufsize'])

    fixed_crf = final_budget.get('fixed_crf')

    # --- Stage 3: encode main video ---
    if main_clips and not keep_original_main:
        for clip in main_clips:
            src = clip_source(clip)
            out_video = os.path.join(encode_dir, '{}_video.{}'.format(clip, video_ext))
            pass_log = os.path.join(work_dir, pass_prefix + '_{}.log'.format(clip))
            cd = clip_data.get(clip, {'aud': 0, 'sub': 0, 'h': 1080})
            if cd['h'] == 0:
                continue
            prep = main_prepare.get(clip, {'audio_tracks': 0, 'sub_tracks': 0})
            audio_tracks = prep['audio_tracks']
            sub_tracks = prep['sub_tracks']

            if fixed_crf is not None:
                # Fixed CRF override (size target not enforced)
                sys.stderr.write('    CRF {} (fixed override)...\n'.format(fixed_crf))
                pass_ok = False
                for attempt in range(3):
                    cmd = ['ffmpeg', '-y', '-v', 'error', '-stats', '-i', src,
                           '-map', '0:v:0', '-c:v', enc_lib, '-preset', main_preset,
                           '-crf', str(fixed_crf), '-maxrate', main_maxrate,
                           '-bufsize', main_bufsize]
                    if not is_hevc:
                        cmd += ['-x264opts', 'bluray-compat=1']
                    cmd += ['-an', out_video]
                    cmd = apply_nice(cmd)
                    try:
                        r = subprocess.run(cmd, timeout=None, capture_output=False)
                        if r.returncode == 0:
                            pass_ok = True
                            break
                        if r.returncode < 0 and os.path.isfile(out_video) and os.path.getsize(out_video) > 0:
                            pass_ok = True
                            break
                    except Exception:
                        if os.path.isfile(out_video) and os.path.getsize(out_video) > 0:
                            pass_ok = True
                            break
                    sys.stderr.write('  CRF attempt {} failed - retrying\n'.format(attempt + 1))
                    for f in glob.glob(out_video + '*'):
                        try:
                            os.remove(f)
                        except Exception:
                            pass
                if pass_ok:
                    sys.stderr.write('    done ({} audio, {} subtitle)\n'.format(audio_tracks, sub_tracks))
                else:
                    sys.stderr.write('  CRF encode failed\n')
                    continue
            elif main_passes == 1:
                # Single-pass VBR
                sys.stderr.write('    Single pass...\n')
                pass_ok = False
                for attempt in range(3):
                    cmd = ['ffmpeg', '-y', '-v', 'error', '-stats', '-i', src,
                           '-map', '0:v:0', '-c:v', enc_lib, '-preset', main_preset,
                           '-b:v', main_bitrate, '-maxrate', main_maxrate, '-bufsize', main_bufsize]
                    if not is_hevc:
                        cmd += ['-x264opts', 'bluray-compat=1']
                    cmd += ['-an', out_video]
                    cmd = apply_nice(cmd)
                    try:
                        r = subprocess.run(cmd, timeout=None, capture_output=False)
                        if r.returncode == 0:
                            pass_ok = True
                            break
                        if r.returncode < 0 and os.path.isfile(out_video) and os.path.getsize(out_video) > 0:
                            pass_ok = True
                            break
                    except Exception:
                        if os.path.isfile(out_video) and os.path.getsize(out_video) > 0:
                            pass_ok = True
                            break
                    sys.stderr.write('  Single pass attempt {} failed - retrying\n'.format(attempt + 1))
                    for f in glob.glob(out_video + '*'):
                        try:
                            os.remove(f)
                        except Exception:
                            pass

                if pass_ok:
                    sys.stderr.write('    done ({} audio, {} subtitle)\n'.format(audio_tracks, sub_tracks))
                else:
                    sys.stderr.write('  Single pass failed\n')
                    continue
            else:
                # Two-pass VBR

                # Helper to detect passlog for any encoder (x264 uses -0.log, x265 may vary)
                def passlog_exists():
                    return bool(glob.glob(pass_log + '*'))

                # Clean orphaned passlogs
                for f in glob.glob(pass_log + '*'):
                    try:
                        os.remove(f)
                    except Exception:
                        pass

                sys.stderr.write('    Pass 1/2...\n')
                for attempt in range(3):
                    cmd = ['ffmpeg', '-y', '-v', 'error', '-stats', '-i', src,
                           '-map', '0:v:0', '-c:v', enc_lib, '-preset', main_preset,
                           '-b:v', main_bitrate]
                    if not is_hevc:
                        cmd += ['-x264opts', 'bluray-compat=1']
                    cmd += ['-pass', '1', '-passlogfile', pass_log,
                            '-an', '-f', 'null', '/dev/null']
                    cmd = apply_nice(cmd)
                    try:
                        r = subprocess.run(cmd, timeout=None, capture_output=False)
                        if r.returncode == 0:
                            break
                    except Exception:
                        pass
                    if passlog_exists():
                        break  # stats file exists = pass 1 actually finished
                    sys.stderr.write('  Pass 1 attempt {} failed - retrying\n'.format(attempt + 1))

                if not passlog_exists():
                    sys.stderr.write('  Pass 1 failed - skipping\n')
                    continue

                # Pass 2
                pass2_ok = False
                sys.stderr.write('    Pass 2/2...\n')
                for attempt in range(3):
                    cmd = ['ffmpeg', '-y', '-v', 'error', '-stats', '-i', src,
                           '-map', '0:v:0', '-c:v', enc_lib, '-preset', main_preset,
                           '-b:v', main_bitrate, '-maxrate', main_maxrate, '-bufsize', main_bufsize]
                    if not is_hevc:
                        cmd += ['-x264opts', 'bluray-compat=1']
                    cmd += ['-pass', '2', '-passlogfile', pass_log,
                            '-an', out_video]
                    cmd = apply_nice(cmd)
                    try:
                        r = subprocess.run(cmd, timeout=None, capture_output=False)
                        if r.returncode == 0:
                            pass2_ok = True
                            break
                        # Negative returncode = killed by signal (partial output may be usable)
                        if r.returncode < 0 and os.path.isfile(out_video) and os.path.getsize(out_video) > 0:
                            pass2_ok = True
                            break
                    except Exception:
                        # subprocess.run itself failed (e.g. shell crash); partial output may be usable
                        if os.path.isfile(out_video) and os.path.getsize(out_video) > 0:
                            pass2_ok = True
                            break
                    sys.stderr.write('  Pass 2 attempt {} failed - retrying\n'.format(attempt + 1))
                    for f in glob.glob(pass_log + '*'):
                        try:
                            os.remove(f)
                        except Exception:
                            pass

                if pass2_ok:
                    sys.stderr.write('    done ({} audio, {} subtitle)\n'.format(audio_tracks, sub_tracks))
                    for f in glob.glob(pass_log + '*'):
                        try:
                            os.remove(f)
                        except Exception:
                            pass
                else:
                    sys.stderr.write('  Pass 2 failed\n')
                    for f in glob.glob(pass_log + '*'):
                        try:
                            os.remove(f)
                        except Exception:
                            pass
                    if os.path.isfile(out_video):
                        try:
                            os.remove(out_video)
                        except Exception:
                            pass


if __name__ == '__main__':
    main()
