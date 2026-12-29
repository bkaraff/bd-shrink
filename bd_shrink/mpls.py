#!/usr/bin/env python3
"""MPLS playlist parser extracted from bd_shrink.sh."""
import json
import os
import struct
import sys


def parse_mpls(path):
    with open(path, 'rb') as f:
        data = f.read()
    if len(data) < 20 or data[:4] != b'MPLS':
        return None

    pl_offset = struct.unpack_from('>I', data, 8)[0]
    pm_offset = struct.unpack_from('>I', data, 12)[0]
    num_playitems = struct.unpack_from('>H', data, pl_offset + 6)[0]
    num_subpaths = struct.unpack_from('>H', data, pl_offset + 8)[0]
    num_marks = struct.unpack_from('>H', data, pm_offset + 6)[0]

    items = []
    off = pl_offset + 10
    for _ in range(num_playitems):
        plen = struct.unpack_from('>H', data, off)[0]
        clip = data[off + 2:off + 7].decode('ascii')
        codec = data[off + 7:off + 11].decode('ascii')
        in_time = struct.unpack_from('>I', data, off + 14)[0]
        out_time = struct.unpack_from('>I', data, off + 18)[0]
        items.append({
            'clip': clip,
            'codec': codec,
            'in_time': in_time,
            'out_time': out_time,
            'duration': (out_time - in_time) / 45000.0,
        })
        off += 2 + plen

    # Parse SubPaths: extract SubPlayItem clips, then advance to AppInfoPlayList.
    # BDMV spec: SubPath length is a 4-byte uint (not 2-byte as previously coded).
    # SubPath layout:
    #   length(4) | type(1) | repeat(1) | reserved(2) | num_sub_playitems(2) | SubPlayItems...
    # SubPlayItem layout:
    #   length(2) | clip_id(5) | codec(4) | flags... | IN_time(4) | OUT_time(4) | ...
    subpath_items = []
    for _ in range(num_subpaths):
        splen = struct.unpack_from('>I', data, off)[0]
        sub_end = off + 4 + splen
        sub_off = off + 4
        if sub_off + 6 <= sub_end and sub_off + 6 <= len(data):
            num_spi = struct.unpack_from('>H', data, sub_off + 4)[0]
            spi_off = sub_off + 6
            for _ in range(num_spi):
                if spi_off + 11 > sub_end or spi_off + 11 > len(data):
                    break
                spi_len = struct.unpack_from('>H', data, spi_off)[0]
                clip = data[spi_off + 2:spi_off + 7].decode('ascii', errors='replace')
                codec = data[spi_off + 7:spi_off + 11].decode('ascii', errors='replace')
                subpath_items.append({
                    'clip': clip,
                    'codec': codec,
                    'in_time': 0,
                    'out_time': 0,
                    'duration': 0,
                })
                spi_off += 2 + spi_len
        off = sub_end

    items.extend(subpath_items)

    # Read PlayList_type from AppInfoPlayList (1 = menu/interactive)
    playlist_type = 0
    if off + 5 < len(data):
        appinfo_len = struct.unpack_from('>I', data, off)[0]
        if appinfo_len >= 5:
            playlist_type = data[off + 5]

    marks = []
    if num_marks > 0:
        moff = pm_offset + 8
        for _ in range(num_marks):
            mark_type = data[moff + 1] if moff + 1 < len(data) else 0
            ref_to_playitem = struct.unpack_from('>H', data, moff + 2)[0] if moff + 3 < len(data) else 0
            mark_time = struct.unpack_from('>I', data, moff + 4)[0] if moff + 7 < len(data) else 0
            marks.append({
                'type': mark_type,
                'time': mark_time / 45000.0,
                'playitem': ref_to_playitem,
            })
            moff += 14

    chapters = [m for m in marks if m['type'] == 1]
    chapter_times = sorted([m['time'] for m in chapters])

    return {
        'playitems': items,
        'subpaths': num_subpaths,
        'duration': sum(i['duration'] for i in items),
        'chapters': len(chapters),
        'chapter_times': [round(t, 2) for t in chapter_times],
        'playlist_type': playlist_type,
    }


def parse_playlist_dir(playlist_dir):
    results = {}
    for fname in sorted(os.listdir(playlist_dir)):
        if fname.endswith('.mpls'):
            fpath = os.path.join(playlist_dir, fname)
            parsed = parse_mpls(fpath)
            if parsed:
                results[fname] = parsed
    return results


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    results = parse_playlist_dir(argv[0])
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
