#!/usr/bin/env python3
"""Space budget / bitrate calculation for bd_shrink.sh.

Two-stage budgeting:
  * calculate_budget() produces a dry-run/pre-encode estimate from inventory.
  * finalize_budget() recomputes the main video bitrate using measured sizes
    of the encoded extras and extracted main audio/subtitle files.
"""
import argparse
import json
import re
import sys

MIB = 1048576
GIB = 1073741824
DEFAULT_TARGET_MIB = 23500  # BD-RB BD25 default
DEFAULT_SAFETY_MARGIN_PCT = 2.0
DEFAULT_FIXED_OVERHEAD_MIB = 32.0
MUX_OVERHEAD_RATIO = 0.03  # tsMuxeR/M2TS packet and padding overhead estimate
EST_SUBTITLE_BITRATE = 50_000  # rough PGS bitrate estimate for pre-budget
MIN_MAIN_BITRATE = 1_000_000
MAX_MAIN_BITRATE = 40_000_000
MAXRATE_CAP = 40_000_000
BUFSIZE_CAP = 30_000_000
EXTRAS_BASELINE_BITRATE = 3_000_000  # 720p CRF 22 estimate
EXTRAS_BASELINE_CRF = 22.0

MPEG_AUDIO_CODECS = ('mp3', 'mp3float', 'mp2', 'mp2float')
DVD_SUB_CODECS = ('dvd_subtitle', 'dvdsub', 'dvd_sub', 'dvd')
LOSSLESS_AUDIO_CODECS = frozenset({
    'truehd', 'mlp', 'flac', 'alac',
    'pcm_bluray', 'pcm_s16be', 'pcm_s24be', 'pcm_s16le', 'pcm_s24le',
})
BD_AUDIO_COPY_CODECS = frozenset({
    'ac3', 'eac3', 'dts', 'truehd',
    'pcm_bluray', 'pcm_s16be', 'pcm_s24be', 'pcm_s16le', 'pcm_s24le',
})
AUDIO_FALLBACK_RATES = {
    'dts': 1509000, 'truehd': 2000000, 'eac3': 1536000, 'pcm_bluray': 4608000,
}


def parse_bitrate_kbps(value):
    return int(str(value).replace('k', ''))


def parse_video_bitrate_bps(value):
    """Parse a video bitrate in kbps (e.g. '15000' or '15000k') to bps."""
    s = str(value).strip().lower()
    if s.endswith('k'):
        s = s[:-1]
    return int(float(s) * 1000)


def bitrate_limits(bitrate):
    """Return (maxrate, bufsize) in bits/sec for the main encode."""
    return (min(int(bitrate * 1.1), MAXRATE_CAP),
            min(int(bitrate * 1.5), BUFSIZE_CAP))


def effective_audio_bitrate_bps(stream, target_bps, reencode_audio,
                                default_rate=640000):
    """Return (output_bitrate_bps, reencoded) for one audio stream.

    In passthrough mode uses the source bitrate estimate. In re-encode mode,
    lossless/non-BD codecs and tracks above target bitrate are re-encoded to
    AC3 at target_bps; compatible lossy tracks at/below target are copied.
    """
    codec = stream.get('codec_name', stream.get('codec', ''))
    rate = int(stream.get('bit_rate', 0) or 0)
    if not reencode_audio:
        if rate == 0:
            rate = AUDIO_FALLBACK_RATES.get(codec, default_rate)
        return rate, False
    if codec in LOSSLESS_AUDIO_CODECS or codec not in BD_AUDIO_COPY_CODECS:
        return int(target_bps), True
    if rate == 0 or rate > int(target_bps):
        return int(target_bps), True
    return rate, False


def _parse_scale(value):
    m = re.match(r'^\s*(\d+)\s*[xX:]\s*(\d+)\s*$', str(value))
    if m:
        return int(m.group(1)), int(m.group(2))
    return 1280, 720


def _clips_for_playlists(clf, pl_list):
    result = set()
    for pl_name in pl_list:
        pd = clf['details'].get(pl_name, {})
        for c in pd.get('clips', []):
            result.add(c)
    return result


def _resolve_clip_sets(clf):
    main_clips = _clips_for_playlists(clf, clf['main_movie'])
    extras_clips = _clips_for_playlists(clf, clf['extras']) - main_clips
    menu_clips = _clips_for_playlists(clf, clf['menus'])
    extras_clips -= menu_clips
    return main_clips, extras_clips, menu_clips


def _count_subtitle_tracks(clip):
    return sum(1 for s in clip.get('subtitles', [])
               if s.get('codec', s.get('codec_name', '')) not in DVD_SUB_CODECS)


def estimate_extras_video_bitrate(clip, extras_scale, extras_crf):
    """Heuristic video bitrate for a re-encoded extra.

    Scales the 720p/CRF22 baseline (3 Mbps) by output pixel area and by
    approx. 2x per 6 CRF steps.
    """
    src_w, src_h = 1920, 1080
    for v in clip.get('video', []):
        w = v.get('width') or 0
        h = v.get('height') or 0
        if w > 0 and h > 0:
            src_w, src_h = w, h
            break
    if src_h > 720:
        out_w, out_h = _parse_scale(extras_scale)
    else:
        out_w, out_h = src_w, src_h
    pixel_ratio = (out_w * out_h) / (1280 * 720) if out_w * out_h > 0 else 1.0
    try:
        crf = float(extras_crf)
    except (TypeError, ValueError):
        crf = EXTRAS_BASELINE_CRF
    crf_factor = 2.0 ** ((EXTRAS_BASELINE_CRF - crf) / 6.0)
    bps = EXTRAS_BASELINE_BITRATE * pixel_ratio * crf_factor
    return max(100_000.0, bps)


def _audio_output_bitrate_sum(audio_streams, default_rate, reencode_audio,
                              target_bps_func):
    total = 0
    actual_idx = 0
    for a in audio_streams:
        codec = a.get('codec_name', a.get('codec', ''))
        if codec in MPEG_AUDIO_CODECS:
            continue
        target = target_bps_func(actual_idx)
        rate, _ = effective_audio_bitrate_bps(
            a, target, reencode_audio, default_rate=default_rate)
        total += rate
        actual_idx += 1
    return total


def _estimate_extras(inv, clf, extras_clips, extras_scale, extras_crf,
                     reencode_audio, extras_ab_bps):
    clips = inv['clips']
    extras_original_size = 0
    extras_final_size = 0
    extras_details = {}
    mux_factor = 1.0 + MUX_OVERHEAD_RATIO
    for c in sorted(extras_clips):
        cs = clips.get(c, {})
        original = cs.get('size_bytes', 0)
        extras_original_size += original
        dur = cs.get('duration_sec', 0)
        is_hd = False
        resolution = None
        for v in cs.get('video', []):
            h = v.get('height', 0) or 0
            w = v.get('width', 0) or 0
            if h > 576:  # PAL SD threshold
                is_hd = True
                resolution = f"{w}x{h}"
        will_reencode = is_hd and dur > 0
        if will_reencode:
            video_bps = estimate_extras_video_bitrate(cs, extras_scale, extras_crf)
            audio_bps = _audio_output_bitrate_sum(
                cs.get('audio', []), 256000, reencode_audio,
                lambda _idx: extras_ab_bps)
            sub_bps = _count_subtitle_tracks(cs) * EST_SUBTITLE_BITRATE
            elementary = dur * (video_bps + audio_bps + sub_bps) / 8
            final_size = elementary * mux_factor
        else:
            video_bps = 0.0
            elementary = original
            final_size = original
        extras_final_size += final_size
        extras_details[c] = {
            'duration': dur,
            'original_mb': round(original / MIB, 1),
            'resolution': resolution,
            'is_hd': is_hd,
            'will_reencode': will_reencode,
            'estimated_video_bitrate': int(video_bps),
            'estimated_mb': round(final_size / MIB, 1),
        }
    return extras_original_size, extras_final_size, extras_details


def _main_audio_estimate(inv, main_clips, total_main_dur,
                         reencode_audio, main_ab_bps, commentary_ab_bps):
    first_cid = sorted(main_clips)[0] if main_clips else None
    first_clip = inv['clips'].get(first_cid, {}) if first_cid else {}
    src_audio = first_clip.get('audio', [])
    main_audio_count = min(8, max(1, len(src_audio))) if total_main_dur > 0 else 0
    main_audio_tracks = 0
    main_audio_size = 0
    actual_idx = 0
    for i in range(main_audio_count):
        if i >= len(src_audio):
            break
        a = src_audio[i]
        codec = a.get('codec_name', a.get('codec', ''))
        if codec in MPEG_AUDIO_CODECS:
            continue
        target_bps = main_ab_bps if actual_idx == 0 else commentary_ab_bps
        rate, _ = effective_audio_bitrate_bps(
            a, target_bps, reencode_audio, default_rate=640000)
        main_audio_size += int((rate * total_main_dur) / 8)
        if actual_idx > 0:
            main_audio_tracks += 1
        actual_idx += 1
    return main_audio_count, main_audio_tracks, main_audio_size, first_clip


def _build_warnings(total_main_dur, usable_bytes, main_video_elem_budget,
                    raw_bitrate, menu_used, extras_used_final, main_other_elem,
                    mux_factor, total_menu_source):
    warnings = []
    if total_main_dur <= 0:
        warnings.append('No main movie duration found; cannot compute main video bitrate')
    if usable_bytes <= 0:
        warnings.append('Target too small after safety margin and fixed overhead')
    used_fixed = menu_used + extras_used_final + mux_factor * main_other_elem
    if total_main_dur > 0:
        if main_video_elem_budget <= 0:
            warnings.append(
                'Target too small for menus/extras/audio; main video bitrate clamped to 1 Mbps floor')
        elif raw_bitrate < MIN_MAIN_BITRATE:
            warnings.append(
                f'Main video bitrate ({raw_bitrate / 1_000_000:.2f} Mbps) below 1 Mbps floor; '
                'output may exceed target')
        elif raw_bitrate > MAX_MAIN_BITRATE:
            warnings.append(
                f'Main video bitrate capped at {MAX_MAIN_BITRATE / 1_000_000:.2f} Mbps '
                f'(budget allows {raw_bitrate / 1_000_000:.2f} Mbps); '
                'output will be smaller than target')
    if used_fixed > usable_bytes:
        warnings.append('Menus/orphans + extras + audio/subtitles exceed usable target space')
    if total_menu_source and menu_used == 0:
        pass  # movie-only ignores menus without warning
    return warnings


def _timing_str(total_main_dur):
    return f"{int(total_main_dur // 3600)}h{int((total_main_dur % 3600) // 60)}m"


def calculate_budget(inv, clf, *,
                     target_mib=None, target_gib=None,
                     extras_scale='1280:720', extras_crf=22,
                     safety_margin_pct=DEFAULT_SAFETY_MARGIN_PCT,
                     fixed_overhead_mib=None,
                     movie_only=False, no_extras=False,
                     extras_audio_bitrate='128k', main_audio_bitrate='640k',
                     commentary_audio_bitrate='128k', reencode_audio=False,
                     fixed_bitrate_bps=None, fixed_crf=None):
    clips = inv['clips']

    if target_gib is not None:
        target_mib = int(round(float(target_gib) * 1024))
    if target_mib is None:
        target_mib = DEFAULT_TARGET_MIB
    if fixed_overhead_mib is None:
        fixed_overhead_mib = DEFAULT_FIXED_OVERHEAD_MIB

    target_bytes = int(target_mib * MIB)
    safety_margin_bytes = int(target_bytes * float(safety_margin_pct) / 100.0)
    overhead_bytes = int(float(fixed_overhead_mib) * MIB)
    usable_bytes = target_bytes - safety_margin_bytes - overhead_bytes

    main_clips, extras_clips, menu_clips = _resolve_clip_sets(clf)
    orphans = clf['orphans']

    # Menu/orphan clips are copied verbatim (already M2TS sizes)
    menu_size = sum(clips.get(c, {}).get('size_bytes', 0) for c in menu_clips)
    orphan_size = sum(clips.get(c, {}).get('size_bytes', 0) for c in orphans)
    total_menu_source = menu_size + orphan_size

    main_original_size = sum(clips.get(c, {}).get('size_bytes', 0) for c in main_clips)

    extras_ab_bps = parse_bitrate_kbps(extras_audio_bitrate) * 1000
    main_ab_bps = parse_bitrate_kbps(main_audio_bitrate) * 1000
    commentary_ab_bps = parse_bitrate_kbps(commentary_audio_bitrate) * 1000
    extras_original_size, extras_final_size, extras_clip_details = _estimate_extras(
        inv, clf, extras_clips, extras_scale, extras_crf,
        reencode_audio, extras_ab_bps)

    if no_extras:
        extras_original_size = 0
        extras_final_size = 0
        extras_clip_details = {}

    if movie_only:
        # Movie-only: disc output contains only the main movie (plus its streams)
        menu_used = 0
        extras_original_used = 0
        extras_final_used = 0
    else:
        menu_used = total_menu_source
        extras_original_used = extras_original_size
        extras_final_used = extras_final_size

    if movie_only and clf['main_movie']:
        # The encoder encodes the full clip files for the first main playlist
        # (no playitem in/out trimming), so budget using encoded clip duration.
        detail = clf['details'].get(clf['main_movie'][0], {})
        pl_clips = detail.get('clips', [])
        total_main_dur = sum(clips.get(c, {}).get('duration_sec', 0)
                             for c in pl_clips)
        if total_main_dur <= 0:
            total_main_dur = detail.get('duration', 0)
    else:
        total_main_dur = sum(clips.get(c, {}).get('duration_sec', 0) for c in main_clips)

    main_audio_count, main_audio_tracks, main_audio_est, first_clip = _main_audio_estimate(
        inv, main_clips, total_main_dur,
        reencode_audio, main_ab_bps, commentary_ab_bps)
    main_sub_tracks = _count_subtitle_tracks(first_clip) if total_main_dur > 0 else 0
    main_sub_est = int(main_sub_tracks * EST_SUBTITLE_BITRATE * total_main_dur / 8)

    mux_factor = 1.0 + MUX_OVERHEAD_RATIO
    # usable bytes for all main streams (after M2TS overhead) minus non-main output
    main_final_budget = usable_bytes - menu_used - extras_final_used
    main_elem_budget = main_final_budget / mux_factor
    main_video_elem_budget = main_elem_budget - main_audio_est - main_sub_est

    if total_main_dur > 0:
        raw_bitrate = int(main_video_elem_budget * 8 / total_main_dur)
        main_bitrate = max(MIN_MAIN_BITRATE, min(raw_bitrate, MAX_MAIN_BITRATE))
    else:
        raw_bitrate = 0
        main_bitrate = 0
    if fixed_bitrate_bps is not None:
        main_bitrate = int(fixed_bitrate_bps)
    main_maxrate, main_bufsize = bitrate_limits(main_bitrate)

    main_video_elem_bytes = main_bitrate * total_main_dur / 8 if total_main_dur > 0 else 0
    estimated_output_bytes = int(
        overhead_bytes + menu_used + extras_final_used
        + mux_factor * (main_audio_est + main_sub_est + main_video_elem_bytes))

    warnings = _build_warnings(
        total_main_dur, usable_bytes, main_video_elem_budget, raw_bitrate,
        menu_used, extras_final_used, main_audio_est + main_sub_est,
        mux_factor, total_menu_source)
    if fixed_bitrate_bps is not None:
        warnings.append(
            f'Fixed bitrate override active ({main_bitrate / 1_000_000:.2f} Mbps); '
            'budget calculation ignored')
    if fixed_crf is not None:
        warnings.append(
            f'Fixed CRF override active (CRF {fixed_crf}); size target is not enforced')

    return {
        'stage': 'pre',
        'target_mib': target_mib,
        'target_gib': round(target_mib / 1024.0, 2),
        'target_bytes': target_bytes,
        'safety_margin_pct': float(safety_margin_pct),
        'safety_margin_bytes': safety_margin_bytes,
        'fixed_overhead_mib': float(fixed_overhead_mib),
        'overhead_mb': float(fixed_overhead_mib),
        'overhead_bytes': overhead_bytes,
        'mux_overhead_pct': MUX_OVERHEAD_RATIO * 100.0,
        'mux_overhead_ratio': MUX_OVERHEAD_RATIO,
        'usable_bytes': int(usable_bytes),
        'movie_only': bool(movie_only),
        'no_extras': bool(no_extras),
        'extras_scale': extras_scale,
        'extras_crf': extras_crf,
        'main_audio_bitrate': main_audio_bitrate,
        'extras_audio_bitrate': extras_audio_bitrate,
        'commentary_audio_bitrate': commentary_audio_bitrate,
        'reencode_audio': bool(reencode_audio),
        'audio_mode': 'reencode' if reencode_audio else 'passthrough',
        'fixed_bitrate_bps': int(fixed_bitrate_bps) if fixed_bitrate_bps is not None else None,
        'fixed_crf': int(fixed_crf) if fixed_crf is not None else None,
        'keep_original_main': False,
        'menu_size_mb': round(menu_used / MIB, 1),
        'extras_original_mb': round(extras_original_used / MIB, 1),
        'extras_estimated_mb': round(extras_final_used / MIB, 1),
        'main_original_mb': round(main_original_size / MIB, 1),
        'main_audio_estimated_mb': round(main_audio_est / MIB, 1),
        'main_subs_estimated_mb': round(main_sub_est / MIB, 1),
        'main_available_mb': round(main_video_elem_budget / MIB, 1),
        'available_bytes': int(main_video_elem_budget),
        'main_bitrate': main_bitrate,
        'main_bitrate_mbps': round(main_bitrate / 1_000_000, 2),
        'main_maxrate': main_maxrate,
        'main_bufsize': main_bufsize,
        'main_duration_sec': total_main_dur,
        'main_duration_str': _timing_str(total_main_dur),
        'main_audio_tracks': main_audio_count,
        'commentary_tracks': main_audio_tracks,
        'commentary_bitrate': parse_bitrate_kbps(commentary_audio_bitrate),
        'estimated_output_bytes': estimated_output_bytes,
        'extras_details': extras_clip_details,
        'warnings': warnings,
    }


def _measured_extras(pre, inv, clf, measured):
    mux_factor = 1.0 + pre.get('mux_overhead_ratio', MUX_OVERHEAD_RATIO)
    clips = inv['clips']
    _, extras_clips, menu_clips = _resolve_clip_sets(clf)
    orphans = clf['orphans']
    movie_only = pre.get('movie_only', False)
    no_extras = pre.get('no_extras', False)

    menu_source = (sum(clips.get(c, {}).get('size_bytes', 0) for c in menu_clips)
                   + sum(clips.get(c, {}).get('size_bytes', 0) for c in orphans))
    menu_used = 0 if movie_only else menu_source

    extras_details = pre.get('extras_details', {})
    extras_original_source = sum(clips.get(c, {}).get('size_bytes', 0)
                                 for c in extras_clips)
    if movie_only or no_extras:
        copied_extras = 0
        extras_original_used = 0
        extras_encoded_elem = 0
    else:
        copied_extras = sum(
            clips.get(c, {}).get('size_bytes', 0)
            for c in extras_clips
            if not extras_details.get(c, {}).get('will_reencode', False))
        extras_original_used = extras_original_source
        extras_encoded_elem = int(measured.get('extras_encoded_elementary_bytes', 0))
    extras_final = copied_extras + extras_encoded_elem * mux_factor
    return {
        'menu_used': menu_used,
        'extras_final': extras_final,
        'extras_copied': copied_extras,
        'extras_original_used': extras_original_used,
        'extras_encoded_elem': extras_encoded_elem,
    }


def main_original_fits_budget(pre, inv, clf, extras_encoded_elementary_bytes):
    """True if copying original main clips fits remaining budget (surgical)."""
    if pre.get('movie_only', False):
        return False
    if pre.get('fixed_bitrate_bps') is not None or pre.get('fixed_crf') is not None:
        return False
    m = _measured_extras(
        pre, inv, clf,
        {'extras_encoded_elementary_bytes': extras_encoded_elementary_bytes})
    main_clips, _, _ = _resolve_clip_sets(clf)
    clips = inv['clips']
    main_original = sum(clips.get(c, {}).get('size_bytes', 0) for c in main_clips)
    if main_original <= 0:
        return False
    remaining = pre['usable_bytes'] - m['menu_used'] - m['extras_final']
    return main_original <= remaining


def finalize_budget(pre, inv, clf, measured, keep_original_main=False):
    """Recompute main bitrate using measured stage-1 output sizes.

    measured keys:
      extras_encoded_elementary_bytes: sum of encoded extras video/audio/sub files
      main_audio_bytes: sum of extracted main audio files
      main_sub_bytes: sum of extracted main subtitle files
    """
    mux_factor = 1.0 + pre.get('mux_overhead_ratio', MUX_OVERHEAD_RATIO)
    m = _measured_extras(pre, inv, clf, measured)
    main_clips, _, _ = _resolve_clip_sets(clf)
    clips = inv['clips']

    if keep_original_main:
        main_original = sum(clips.get(c, {}).get('size_bytes', 0) for c in main_clips)
        main_bitrate = 0
        main_maxrate = 0
        main_bufsize = 0
        main_audio = 0
        main_sub = 0
        estimated_output_bytes = int(
            pre['overhead_bytes'] + m['menu_used'] + m['extras_final'] + main_original)
        remaining = int(pre['usable_bytes'] - m['menu_used'] - m['extras_final'])
        warnings = []
        out = dict(pre)
        out.update({
            'stage': 'final',
            'pre_budget_main_bitrate': pre.get('main_bitrate'),
            'pre_budget_main_bitrate_mbps': pre.get('main_bitrate_mbps'),
            'keep_original_main': True,
            'main_original_copied_mb': round(main_original / MIB, 1),
            'menu_size_mb': round(m['menu_used'] / MIB, 1),
            'extras_original_mb': round(m['extras_original_used'] / MIB, 1),
            'extras_estimated_mb': round(m['extras_final'] / MIB, 1),
            'extras_encoded_elementary_mb': round(m['extras_encoded_elem'] / MIB, 1),
            'extras_copied_mb': round(m['extras_copied'] / MIB, 1),
            'main_audio_measured_mb': 0.0,
            'main_subs_measured_mb': 0.0,
            'main_available_mb': round(remaining / MIB, 1),
            'available_bytes': remaining,
            'main_bitrate': main_bitrate,
            'main_bitrate_mbps': 0.0,
            'main_maxrate': main_maxrate,
            'main_bufsize': main_bufsize,
            'estimated_output_bytes': estimated_output_bytes,
            'estimated_output_mb': round(estimated_output_bytes / MIB, 1),
            'warnings': warnings,
        })
        return out

    main_audio = int(measured.get('main_audio_bytes', 0))
    main_sub = int(measured.get('main_sub_bytes', 0))
    main_other_elem = main_audio + main_sub

    usable_bytes = pre['target_bytes'] - pre['safety_margin_bytes'] - pre['overhead_bytes']
    main_final_budget = usable_bytes - m['menu_used'] - m['extras_final']
    main_elem_budget = main_final_budget / mux_factor
    main_video_elem_budget = main_elem_budget - main_other_elem

    total_main_dur = pre.get('main_duration_sec', 0)
    if total_main_dur > 0:
        raw_bitrate = int(main_video_elem_budget * 8 / total_main_dur)
        main_bitrate = max(MIN_MAIN_BITRATE, min(raw_bitrate, MAX_MAIN_BITRATE))
    else:
        raw_bitrate = 0
        main_bitrate = 0
    if pre.get('fixed_bitrate_bps') is not None:
        main_bitrate = int(pre['fixed_bitrate_bps'])
    main_maxrate, main_bufsize = bitrate_limits(main_bitrate)
    main_video_elem_bytes = main_bitrate * total_main_dur / 8 if total_main_dur > 0 else 0
    estimated_output_bytes = int(
        pre['overhead_bytes'] + m['menu_used'] + m['extras_final']
        + mux_factor * (main_audio + main_sub + main_video_elem_bytes))

    warnings = _build_warnings(
        total_main_dur, usable_bytes, main_video_elem_budget, raw_bitrate,
        m['menu_used'], m['extras_final'], main_other_elem, mux_factor, 0)
    if pre.get('fixed_bitrate_bps') is not None:
        warnings.append(
            f'Fixed bitrate override active ({main_bitrate / 1_000_000:.2f} Mbps); '
            'budget calculation ignored')
    if pre.get('fixed_crf') is not None:
        warnings.append(
            f'Fixed CRF override active (CRF {pre["fixed_crf"]}); size target is not enforced')

    out = dict(pre)
    out.update({
        'stage': 'final',
        'pre_budget_main_bitrate': pre.get('main_bitrate'),
        'pre_budget_main_bitrate_mbps': pre.get('main_bitrate_mbps'),
        'keep_original_main': False,
        'menu_size_mb': round(m['menu_used'] / MIB, 1),
        'extras_original_mb': round(m['extras_original_used'] / MIB, 1),
        'extras_estimated_mb': round(m['extras_final'] / MIB, 1),
        'extras_encoded_elementary_mb': round(m['extras_encoded_elem'] / MIB, 1),
        'extras_copied_mb': round(m['extras_copied'] / MIB, 1),
        'main_audio_measured_mb': round(main_audio / MIB, 1),
        'main_subs_measured_mb': round(main_sub / MIB, 1),
        'main_available_mb': round(main_video_elem_budget / MIB, 1),
        'available_bytes': int(main_video_elem_budget),
        'main_bitrate': main_bitrate,
        'main_bitrate_mbps': round(main_bitrate / 1_000_000, 2),
        'main_maxrate': main_maxrate,
        'main_bufsize': main_bufsize,
        'estimated_output_bytes': estimated_output_bytes,
        'estimated_output_mb': round(estimated_output_bytes / MIB, 1),
        'warnings': warnings,
    })
    return out


def format_summary(b):
    lines = [
        f"  Target:            {b['target_gib']:.2f} GiB ({b['target_mib']} MiB)",
        f"  Safety margin:     {b['safety_margin_pct']:.1f}% ({b['safety_margin_bytes'] / MIB:.0f} MiB)",
        f"  Fixed overhead:    {b['fixed_overhead_mib']:.0f} MiB",
        f"  Mux overhead:      {b['mux_overhead_pct']:.1f}%",
        (f"  Audio mode:        reencode (main {b['main_audio_bitrate']}, "
         f"commentary {b['commentary_audio_bitrate']}, extras {b['extras_audio_bitrate']})"
         if b.get('reencode_audio') else
         "  Audio mode:        passthrough (copy)"),
        f"  Menus/orphans:     {b['menu_size_mb']} MiB",
        f"  Extras original:   {b['extras_original_mb']} MiB",
        f"  Extras estimated:  {b['extras_estimated_mb']} MiB",
        f"  Main original:     {b['main_original_mb']} MiB",
    ]
    if b.get('stage') == 'final' and b.get('keep_original_main'):
        lines += [
            f"  Main video:        original copy ({b['main_original_copied_mb']} MiB)",
        ]
    elif b.get('stage') == 'final':
        lines += [
            f"  Main audio (meas): {b['main_audio_measured_mb']} MiB",
            f"  Main subs (meas):  {b['main_subs_measured_mb']} MiB",
        ]
    else:
        lines += [
            f"  Main audio est:    {b['main_audio_estimated_mb']} MiB",
            f"  Main subs est:     {b['main_subs_estimated_mb']} MiB",
        ]
    lines += [
        f"  Main available:    {b['main_available_mb']} MiB",
    ]
    if not (b.get('stage') == 'final' and b.get('keep_original_main')):
        lines.append(f"  Main bitrate:      {b['main_bitrate_mbps']} Mbps")
    lines += [
        f"  Main duration:     {b['main_duration_str']}",
        f"  Estimated output:  {b['estimated_output_bytes'] / MIB:.1f} MiB",
    ]
    for warning in b.get('warnings', []):
        lines.append(f"  WARNING: {warning}")
    return '\n'.join(lines)


def format_report(b, actual_bytes):
    target = b['target_bytes']
    est = b.get('estimated_output_bytes', target)
    delta_target = actual_bytes - target
    lines = [
        f"  Target:            {target / MIB:.1f} MiB",
        f"  Estimated output:  {est / MIB:.1f} MiB",
        f"  Actual output:     {actual_bytes / MIB:.1f} MiB",
        f"  Delta vs target:   {delta_target / MIB:+.1f} MiB "
        f"({delta_target / target * 100:+.2f}%)",
    ]
    if actual_bytes > target:
        lines.append(
            f'WARNING: output exceeds target by {delta_target / MIB:.1f} MiB '
            f'(target {b["target_mib"]} MiB)')
    return '\n'.join(lines)


def _add_budget_args(p):
    p.add_argument('inventory')
    p.add_argument('classify')
    p.add_argument('--target-mib', type=int, default=None,
                   help=f'target size in MiB (default: {DEFAULT_TARGET_MIB})')
    p.add_argument('--target-gib', type=float, default=None,
                   help='target size in GiB (overrides --target-mib)')
    p.add_argument('--extras-scale', default='1280:720')
    p.add_argument('--extras-crf', type=int, default=22)
    p.add_argument('--safety-margin', type=float,
                   default=DEFAULT_SAFETY_MARGIN_PCT,
                   help='safety margin percentage of target (default: 2)')
    p.add_argument('--overhead-mb', type=float, default=None,
                   help='fixed overhead in MiB (default: auto/32)')
    p.add_argument('--movie-only', action='store_true')
    p.add_argument('--no-extras', action='store_true')
    p.add_argument('--extras-ab', default='128k')
    p.add_argument('--main-audio', default='640k')
    p.add_argument('--commentary-ab', default='128k')
    p.add_argument('--reencode-audio', action='store_true',
                   help='re-encode lossless/oversized audio to AC3 at configured bitrates')
    p.add_argument('--fixed-bitrate', default=None,
                   help='force main video bitrate in kbps (e.g. 15000 or 15000k)')
    p.add_argument('--fixed-crf', type=int, default=None,
                   help='force main video CRF encode (size target not enforced)')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog='budget.py')
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_budget = sub.add_parser('budget')
    _add_budget_args(p_budget)

    p_summary = sub.add_parser('summary')
    p_summary.add_argument('budget')

    p_report = sub.add_parser('report')
    p_report.add_argument('budget')
    p_report.add_argument('actual_bytes', type=int)

    p_avail = sub.add_parser('available')
    p_avail.add_argument('budget')

    p_mbps = sub.add_parser('mbps')
    p_mbps.add_argument('bitrate')

    args = parser.parse_args(argv)

    if args.cmd == 'budget':
        with open(args.inventory, encoding='utf-8') as f:
            inv = json.load(f)
        with open(args.classify, encoding='utf-8') as f:
            clf = json.load(f)
        target_mib = args.target_mib
        if target_mib is None and args.target_gib is None:
            target_mib = DEFAULT_TARGET_MIB
        b = calculate_budget(
            inv, clf,
            target_mib=target_mib,
            target_gib=args.target_gib,
            extras_scale=args.extras_scale,
            extras_crf=args.extras_crf,
            safety_margin_pct=args.safety_margin,
            fixed_overhead_mib=args.overhead_mb,
            movie_only=args.movie_only,
            no_extras=args.no_extras,
            extras_audio_bitrate=args.extras_ab,
            main_audio_bitrate=args.main_audio,
            commentary_audio_bitrate=args.commentary_ab,
            reencode_audio=args.reencode_audio,
            fixed_bitrate_bps=(
                parse_video_bitrate_bps(args.fixed_bitrate)
                if args.fixed_bitrate is not None else None),
            fixed_crf=args.fixed_crf,
        )
        print(json.dumps(b, indent=2))
    elif args.cmd == 'summary':
        with open(args.budget, encoding='utf-8') as f:
            print(format_summary(json.load(f)))
    elif args.cmd == 'report':
        with open(args.budget, encoding='utf-8') as f:
            print(format_report(json.load(f), args.actual_bytes))
    elif args.cmd == 'available':
        with open(args.budget, encoding='utf-8') as f:
            print(json.load(f)['available_bytes'])
    elif args.cmd == 'mbps':
        print(round(int(args.bitrate) / 1_000_000, 2))


if __name__ == '__main__':
    main()
