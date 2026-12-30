import json
import tempfile
import unittest
from pathlib import Path

from bd_shrink.precompute import fps_float, precompute


class PrecomputeTests(unittest.TestCase):
    def test_fps_float(self):
        self.assertEqual(fps_float('24000/1001'), 23.976)
        self.assertEqual(fps_float('25/1'), 25.0)
        self.assertEqual(fps_float('29.97'), 29.97)
        self.assertEqual(fps_float('garbage'), 23.976)
        self.assertEqual(fps_float('bad/value'), 23.976)

    def test_precompute_writes_all_meta_files(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            work = root / 'work'
            work.mkdir()
            clips_dir = root / 'clips'
            clips_dir.mkdir()

            inv = {
                'clips': {
                    '00001': {
                        'audio': [{}], 'subtitles': [{}, {}],
                        'video': [{'height': 1080, 'width': 1920}],
                    },
                    '00002': {'audio': [], 'subtitles': [], 'video': []},
                },
                'playlists': {
                    '00000.mpls': {'chapter_times': [0, 10.5, 3600.2]},
                },
            }
            budget = {
                'main_bitrate': 20000000,
                'extras_details': {
                    '00001': {'will_reencode': False},
                    '00002': {'will_reencode': True},
                },
            }
            clf = {
                'main_movie': ['00000.mpls'],
                'details': {'00000.mpls': {'clips': ['00001', '00002', '00001']}},
            }
            (clips_dir / '00001.json').write_text(json.dumps({
                'streams': [{'codec_type': 'video', 'r_frame_rate': '24000/1001'}],
            }))
            (clips_dir / '00002.json').write_text(json.dumps({
                'streams': [{'codec_type': 'audio'}],
            }))
            inv_f = root / 'inventory.json'
            budget_f = root / 'budget.json'
            clf_f = root / 'classify.json'
            inv_f.write_text(json.dumps(inv))
            budget_f.write_text(json.dumps(budget))
            clf_f.write_text(json.dumps(clf))

            precompute(str(inv_f), str(budget_f), str(clf_f),
                       str(work), str(clips_dir))

            self.assertEqual(
                (work / '.clip_precompute.txt').read_text().splitlines(),
                ['00001|1|2|1080|1920', '00002|0|0|0|0'])
            self.assertEqual(
                (work / '.budget_values.txt').read_text().splitlines(),
                ['20000000', '22000000', '30000000'])
            self.assertEqual((work / '.extras_clips.txt').read_text(), '00002\n')
            self.assertEqual(
                (work / '.main_clips.txt').read_text().splitlines(),
                ['00001', '00002'])
            self.assertEqual((work / '.main_playlist.txt').read_text(),
                             '00000.mpls\n')
            self.assertEqual((work / '.main_chapters.txt').read_text(),
                             '00:00:00;00:00:10;01:00:00\n')
            self.assertEqual((work / '.clip_fps.txt').read_text().splitlines(),
                             ['00001|23.976', '00002|23.976'])
            self.assertEqual((work / '.main_fps.txt').read_text(), '23.976\n')
            self.assertEqual((work / '.all_clips.txt').read_text().splitlines(),
                             ['00001', '00002'])
            self.assertEqual((work / '.main_counts.txt').read_text(),
                             '2\n0\n0\n')

    def test_budget_values_caps(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            work = root / 'work'
            work.mkdir()
            clips_dir = root / 'clips'
            clips_dir.mkdir()
            inv = {'clips': {}, 'playlists': {}}
            budget = {'main_bitrate': 50000000, 'extras_details': {}}
            clf = {'main_movie': [], 'details': {}}
            inv_f = root / 'inv.json'
            budget_f = root / 'b.json'
            clf_f = root / 'c.json'
            inv_f.write_text(json.dumps(inv))
            budget_f.write_text(json.dumps(budget))
            clf_f.write_text(json.dumps(clf))
            precompute(str(inv_f), str(budget_f), str(clf_f),
                       str(work), str(clips_dir))
            self.assertEqual(
                (work / '.budget_values.txt').read_text().splitlines(),
                ['50000000', '40000000', '30000000'])
            self.assertEqual((work / '.main_chapters.txt').read_text(),
                             '00:00:00\n')


if __name__ == '__main__':
    unittest.main()
