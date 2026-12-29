#!/usr/bin/env python3
"""Content classification extracted from bd_shrink.sh."""
import json
import sys


def classify(inv, keep_one=False):
    playlists = inv['playlists']
    clips = inv['clips']

    # Find the longest playlist -> main movie
    pl_sorted = sorted(playlists.items(), key=lambda x: x[1]['duration'], reverse=True)

    # A playlist qualifies as a potential movie if:
    # - duration > 600 seconds (10 min)
    # - has at least one video stream
    # - not purely short menu animations

    main_movie_pls = []
    extras_pls = []
    menu_pls = []
    orphan_clips = set(clips.keys())

    for pl_name, pl_data in pl_sorted:
        dur = pl_data['duration']
        clip_list = pl_data['clips']

        for c in clip_list:
            orphan_clips.discard(c)

        # PlayList_type 1 = menu (from MPLS AppInfoPlayList)
        if pl_data.get('playlist_type') == 1:
            menu_pls.append(pl_name)
            continue

        # Check if any referenced clip has video
        has_video = False
        is_hd = False
        for c in clip_list:
            cs = clips.get(c, {})
            for v in cs.get('video', []):
                has_video = True
                if v.get('height', 0) and v['height'] >= 720:
                    is_hd = True

        if dur < 5 and not has_video:
            menu_pls.append(pl_name)
        elif dur >= 30:
            extras_pls.append(pl_name)
        else:
            # Short clips with video -> menu animations/transitions
            menu_pls.append(pl_name)

    # Second pass: catch menu-adjacent playlists.
    # Collect clips referenced by known menus, then scan extras for:
    #   - shared clips (e.g. menu background also used by a warning screen)
    #   - zero-chapter + short duration (logos, warnings, transitions)
    menu_clip_set = set()
    for pl_name in menu_pls:
        for c in playlists.get(pl_name, {}).get('clips', []):
            menu_clip_set.add(c)

    adjacent_extras = []
    for pl_name in extras_pls:
        pl = playlists.get(pl_name, {})
        if any(c in menu_clip_set for c in pl.get('clips', [])):
            menu_pls.append(pl_name)
        elif pl.get('chapters', 0) == 0 and pl.get('duration', 0) < 120:
            menu_pls.append(pl_name)
        else:
            adjacent_extras.append(pl_name)
    extras_pls = adjacent_extras

    # Re-classify: the LARGEST long playlist(s) are the main movie.
    # Real movies have both long duration AND large size. Some discs contain
    # bogus playlists that repeat a short clip many times, giving them a huge
    # duration but tiny size; these must not be selected as the main movie.
    # Playlists with similar durations to the size-based main movie are treated
    # as alternate cuts or angles.
    if extras_pls:
        movie_candidates = [pl_name for pl_name in extras_pls
                            if playlists[pl_name]['duration'] >= 600]
        if movie_candidates:
            # Pick the candidate with the largest total size as the main movie
            main_movie_pls = [max(movie_candidates,
                                  key=lambda x: playlists[x].get('total_size_mb', 0))]
            main_dur = playlists[main_movie_pls[0]]['duration']

            # Include other candidates with similar duration as alternate cuts/angles
            new_extras = []
            for pl_name in extras_pls:
                if pl_name == main_movie_pls[0]:
                    continue
                pl_dur = playlists[pl_name]['duration']
                # Similar duration to main movie -> alternate cut/angle
                if main_dur * 0.70 <= pl_dur <= main_dur * 1.30:
                    main_movie_pls.append(pl_name)
                else:
                    new_extras.append(pl_name)
            extras_pls = new_extras
        else:
            # No long playlists; promote the longest extra
            main_movie_pls.append(extras_pls.pop(0))

    # Handle orphan clips (referenced by no playlist — usually menu graphics/sounds)
    orphan_info = {}
    for cid in sorted(orphan_clips):
        cs = clips.get(cid, {})
        orphan_info[cid] = {
            'size_mb': cs.get('size_mb', 0),
            'duration': cs.get('duration_sec', 0),
            'has_video': len(cs.get('video', [])) > 0,
        }

    classification = {
        'main_movie': main_movie_pls,
        'extras': extras_pls,
        'menus': menu_pls,
        'orphans': orphan_info,
    }

    # Detailed per-playlist breakdown
    details = {}
    for pl_name, pl_data in pl_sorted:
        dur_str = f"{int(pl_data['duration']//60)}m{int(pl_data['duration']%60)}s"
        size_mb = pl_data.get('total_size_mb', 0)
        cat = 'main' if pl_name in main_movie_pls else ('extras' if pl_name in extras_pls else 'menu')
        details[pl_name] = {
            'duration': pl_data['duration'],
            'duration_str': dur_str,
            'size_mb': size_mb,
            'category': cat,
            'clips': pl_data['clips'],
            'chapters': pl_data.get('chapters', 0),
        }

    classification['details'] = details

    if keep_one:
        classification['main_movie'] = main_movie_pls[:1]
        # Move the others to extras (they'll be skipped or encoded)
        for pl in main_movie_pls[1:]:
            classification['extras'].append(pl)
            details[pl]['category'] = 'extras'

    return classification


def summary_lines(clf):
    main_list = clf.get('main_movie', [])
    lines = [
        ' '.join(main_list),
        ' '.join(clf.get('extras', [])),
        ' '.join(clf.get('menus', [])),
        str(len(clf.get('orphans', []))),
    ]
    for pl in main_list:
        detail = clf.get('details', {}).get(pl, {})
        lines.append(detail.get('duration_str', '?'))
    return lines


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        raise SystemExit('usage: classify.py <classify|summary> ...')
    cmd, rest = argv[0], argv[1:]
    if cmd == 'classify':
        with open(rest[0], encoding='utf-8') as f:
            inv = json.load(f)
        keep_one = len(rest) > 1 and rest[1] == 'True'
        print(json.dumps(classify(inv, keep_one=keep_one), indent=2))
    elif cmd == 'summary':
        with open(rest[0], encoding='utf-8') as f:
            clf = json.load(f)
        for line in summary_lines(clf):
            print(line)
    else:
        raise SystemExit(f'unknown command: {cmd}')


if __name__ == '__main__':
    main()
