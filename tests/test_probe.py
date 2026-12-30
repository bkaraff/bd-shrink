import json
import tempfile
import unittest
from pathlib import Path

from bd_shrink import probe


class ProbeTests(unittest.TestCase):
    def test_make_mkv_playlists(self):
        orig = probe.subprocess.run

        class Result:
            stdout = '120.5\n'

        probe.subprocess.run = lambda *a, **k: Result()
        try:
            data = probe.make_mkv_playlists('movie.mkv')
        finally:
            probe.subprocess.run = orig
        pl = data['00000.mpls']
        self.assertEqual(pl['duration'], 120.5)
        self.assertEqual(pl['playitems'][0]['out_time'], int(120.5 * 45000))
        self.assertEqual(pl['chapters'], 1)
        self.assertEqual(pl['chapter_times'], [0])

    def test_list_clips_sorted_unique(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'playlists.json').write_text(json.dumps({
                'a.mpls': {'playitems': [{'clip': '00002'}, {'clip': '00001'}]},
                'b.mpls': {'playitems': [{'clip': '00002'}, {'clip': '00003'}]},
            }))
            clips = probe.list_clips(d)
        self.assertEqual(clips, ['00001', '00002', '00003'])

    def test_build_inventory(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d) / 'work'
            clips = work / 'clips'
            clips.mkdir(parents=True)
            (work / 'playlists.json').write_text(json.dumps({
                '00001.mpls': {
                    'playitems': [
                        {'clip': '00001', 'duration': 60.0},
                        {'clip': '00002', 'duration': 30.0},
                        {'clip': '00001', 'duration': 60.0},
                    ],
                    'duration': 150.0,
                    'chapters': 2,
                    'chapter_times': [0.0, 60.0],
                    'subpaths': 0,
                    'playlist_type': 0,
                }
            }))
            (clips / '00001.json').write_text(json.dumps({
                'streams': [
                    {'codec_type': 'video', 'codec_name': 'h264',
                     'width': 1920, 'height': 1080, 'r_frame_rate': '24000/1001',
                     'duration': '60.0', 'bit_rate': '20000000'},
                    {'codec_type': 'audio', 'codec_name': 'ac3', 'channels': 6,
                     'channel_layout': '5.1(side)', 'sample_rate': '48000',
                     'bit_rate': '640000', 'duration': '60.0'},
                    {'codec_type': 'subtitle', 'codec_name': 'hdmv_pgs',
                     'width': 1920, 'height': 1080},
                ],
                'format': {'size': '104857600', 'duration': '60.0'},
            }))
            (clips / '00002.json').write_text(json.dumps({
                'streams': [
                    {'codec_type': 'video', 'codec_name': 'h264',
                     'width': 1920, 'height': 1080, 'r_frame_rate': '25/1',
                     'duration': '30.0', 'bit_rate': '10000000'},
                ],
                'format': {'duration': '30.0'},
            }))
            (clips / 'bad.json').write_text('{not json')
            inv = probe.build_inventory(str(work), str(clips))

        pl = inv['playlists']['00001.mpls']
        self.assertEqual(pl['clips'], ['00001', '00002'])
        self.assertEqual(pl['duration'], 150.0)
        self.assertEqual(pl['chapters'], 2)
        self.assertEqual(pl['total_size_mb'], 100.0)

        c1 = inv['clips']['00001']
        self.assertEqual(c1['size_bytes'], 104857600)
        self.assertEqual(c1['duration_sec'], 60.0)
        self.assertEqual(c1['video'][0]['width'], 1920)
        self.assertEqual(c1['audio'][0]['bit_rate'], 640000)
        self.assertEqual(c1['subtitles'][0]['codec'], 'hdmv_pgs')

        c2 = inv['clips']['00002']
        self.assertEqual(c2['size_bytes'], 0)
        self.assertEqual(c2['duration_sec'], 30.0)
        self.assertIn('error', inv['clips']['bad'])
        self.assertEqual(inv['disc_size_gb'], 0.1)

    def test_inventory_summary(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'inv.json'
            p.write_text(json.dumps({
                'disc_size_gb': 45.67, 'clips': {'a': {}, 'b': {}},
                'playlists': {'p1': {}},
            }))
            s = probe.inventory_summary(str(p))
        self.assertEqual(s, '45.67 GB, 2 clips, 1 playlists')


if __name__ == '__main__':
    unittest.main()
