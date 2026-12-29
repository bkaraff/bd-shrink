import unittest

from bd_shrink.classify import classify, summary_lines


def _clip(height=1080, has_video=True, size_mb=100.0, duration=100.0):
    return {
        'size_bytes': int(size_mb * 1048576),
        'size_mb': size_mb,
        'duration_sec': duration,
        'video': [{'height': height, 'width': 1920}] if has_video else [],
        'audio': [],
        'subtitles': [],
    }


def _pl(duration, size_mb, clips, chapters=1, playlist_type=0):
    return {
        'duration': duration,
        'total_size_mb': size_mb,
        'clips': clips,
        'chapters': chapters,
        'playlist_type': playlist_type,
    }


class ClassifyTests(unittest.TestCase):
    def _fixture(self):
        playlists = {
            '00000.mpls': _pl(6000, 30000, ['c1']),                  # main movie
            '00001.mpls': _pl(5900, 28000, ['c1', 'c2']),            # alternate cut
            '00002.mpls': _pl(120, 500, ['c3']),                     # extra
            '00003.mpls': _pl(30, 100, ['c4'], playlist_type=1),     # menu
            '00004.mpls': _pl(10, 50, ['c5']),                       # short video -> menu
            '00005.mpls': _pl(60, 80, ['c6'], chapters=0),           # menu-adjacent
            '00006.mpls': _pl(9000, 10, ['c7']),                     # bogus long tiny
        }
        clips = {
            'c1': _clip(), 'c2': _clip(), 'c3': _clip(), 'c4': _clip(),
            'c5': _clip(), 'c6': _clip(), 'c7': _clip(), 'orphan': _clip(),
        }
        return {'playlists': playlists, 'clips': clips}

    def test_classification(self):
        clf = classify(self._fixture())
        self.assertEqual(clf['main_movie'], ['00000.mpls', '00001.mpls'])
        self.assertEqual(clf['extras'], ['00006.mpls', '00002.mpls'])
        self.assertEqual(clf['menus'], ['00003.mpls', '00004.mpls', '00005.mpls'])
        self.assertIn('orphan', clf['orphans'])
        self.assertEqual(clf['details']['00000.mpls']['category'], 'main')
        self.assertEqual(clf['details']['00002.mpls']['category'], 'extras')
        self.assertEqual(clf['details']['00003.mpls']['category'], 'menu')

    def test_keep_one_moves_alternates_to_extras(self):
        clf = classify(self._fixture(), keep_one=True)
        self.assertEqual(clf['main_movie'], ['00000.mpls'])
        self.assertIn('00001.mpls', clf['extras'])
        self.assertEqual(clf['details']['00001.mpls']['category'], 'extras')

    def test_promotes_longest_extra_when_no_long_playlist(self):
        inv = {
            'playlists': {
                'a.mpls': _pl(60, 100, ['c1']),
                'b.mpls': _pl(90, 200, ['c2']),
            },
            'clips': {'c1': _clip(), 'c2': _clip()},
        }
        clf = classify(inv)
        self.assertEqual(clf['main_movie'], ['b.mpls'])
        self.assertEqual(clf['extras'], ['a.mpls'])

    def test_summary_lines(self):
        clf = classify(self._fixture())
        lines = summary_lines(clf)
        self.assertEqual(lines[0], '00000.mpls 00001.mpls')
        self.assertEqual(lines[1], '00006.mpls 00002.mpls')
        self.assertEqual(lines[2], '00003.mpls 00004.mpls 00005.mpls')
        self.assertEqual(lines[3], '1')
        self.assertEqual(lines[4:], ['100m0s', '98m20s'])


if __name__ == '__main__':
    unittest.main()
