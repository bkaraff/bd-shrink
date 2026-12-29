import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bd_shrink.budget import calculate_budget, format_summary

REPO_ROOT = Path(__file__).resolve().parents[1]


def _clip(size_mb=100.0, duration=100.0, height=1080, audio=None):
    return {
        'size_bytes': int(size_mb * 1048576),
        'size_mb': size_mb,
        'duration_sec': duration,
        'video': [{'height': height, 'width': 1920}],
        'audio': audio if audio is not None else [
            {'codec': 'ac3', 'bit_rate': 640000}
        ],
        'subtitles': [],
    }


def _details(pls):
    return {name: {'clips': clips} for name, clips in pls.items()}


class BudgetTests(unittest.TestCase):
    def test_movie_only_budget(self):
        inv = {'clips': {'m1': _clip(size_mb=20000, duration=3600)}}
        clf = {
            'main_movie': ['00000.mpls'], 'extras': [], 'menus': [],
            'orphans': {}, 'details': {'00000.mpls': {'duration': 3600, 'clips': ['m1']}},
        }
        b = calculate_budget(
            inv, clf, target_gb=23, overhead_mb=200, extras_scale='1280:720',
            movie_only=True, no_extras=False, extras_audio_bitrate='128k',
            main_audio_bitrate='640k', commentary_audio_bitrate='128k')

        target_available = 23 * 1073741824 - 200 * 1048576
        audio_size = int(640000 * 3600 / 8)
        video_available = int((target_available - audio_size) * 0.95)
        expected_bitrate = max(1000000, int((video_available * 8) / 3600))

        self.assertEqual(b['target_bytes'], 23 * 1073741824)
        self.assertEqual(b['available_bytes'], target_available)
        self.assertEqual(b['main_duration_sec'], 3600)
        self.assertEqual(b['main_duration_str'], '1h0m')
        self.assertEqual(b['main_bitrate'], expected_bitrate)
        self.assertEqual(b['main_bitrate_mbps'], round(expected_bitrate / 1000000, 2))
        self.assertEqual(b['main_audio_tracks'], 1)
        self.assertEqual(b['commentary_tracks'], 0)
        self.assertEqual(b['commentary_bitrate'], 128)
        self.assertEqual(b['menu_size_mb'], 0.0)
        self.assertEqual(b['extras_estimated_mb'], 0.0)

    def test_surgical_extras_menus_and_orphans(self):
        main_audio = [{'codec': 'ac3', 'bit_rate': 448000}]
        inv = {'clips': {
            'm1': _clip(size_mb=5000, duration=1000, audio=main_audio),
            'e_hd': _clip(size_mb=600, duration=100, height=1080,
                          audio=[{'codec': 'ac3', 'bit_rate': 448000}]),
            'e_sd': _clip(size_mb=300, duration=100, height=480,
                          audio=[{'codec': 'ac3', 'bit_rate': 192000}]),
            'mc': _clip(size_mb=10, duration=20, height=1080),
            'oc': _clip(size_mb=5, duration=5, height=720),
        }}
        clf = {
            'main_movie': ['00000.mpls'],
            'extras': ['00001.mpls'],
            'menus': ['00002.mpls'],
            'orphans': {'oc': {'size_mb': 5}},
            'details': {
                '00000.mpls': {'duration': 1000, 'clips': ['m1']},
                '00001.mpls': {'duration': 100, 'clips': ['e_hd', 'e_sd']},
                '00002.mpls': {'duration': 20, 'clips': ['mc']},
            },
        }
        b = calculate_budget(
            inv, clf, target_gb=23, overhead_mb=200, extras_scale='1280:720',
            movie_only=False, no_extras=False, extras_audio_bitrate='128k',
            main_audio_bitrate='640k', commentary_audio_bitrate='128k')

        target_available = 23 * 1073741824 - 200 * 1048576
        extras_est = (100 * (3_000_000 + 448000) / 8
                      + 300 * 1048576)
        expected_available = target_available - 15 * 1048576 - extras_est
        self.assertEqual(b['available_bytes'], int(expected_available))
        self.assertEqual(b['menu_size_mb'], 15.0)
        self.assertEqual(b['extras_original_mb'], 900.0)
        self.assertEqual(b['extras_estimated_mb'],
                         round(extras_est / 1048576, 1))
        self.assertTrue(b['extras_details']['e_hd']['will_reencode'])
        self.assertTrue(b['extras_details']['e_hd']['is_hd'])
        self.assertFalse(b['extras_details']['e_sd']['will_reencode'])
        self.assertFalse(b['extras_details']['e_sd']['is_hd'])

        audio_size = int(448000 * 1000 / 8)
        video_available = int((int(expected_available) - audio_size) * 0.95)
        self.assertEqual(
            b['main_bitrate'], max(1000000, int((video_available * 8) / 1000)))

    def test_no_extras_zeros_extras_but_keeps_menu(self):
        inv = {'clips': {
            'm1': _clip(duration=1000),
            'e1': _clip(duration=100, height=1080),
            'mc': _clip(duration=20, size_mb=7),
        }}
        clf = {
            'main_movie': ['p0'], 'extras': ['p1'], 'menus': ['p2'],
            'orphans': {}, 'details': _details({
                'p0': ['m1'], 'p1': ['e1'], 'p2': ['mc'],
            }),
        }
        b = calculate_budget(
            inv, clf, target_gb=5, overhead_mb=200, extras_scale='1280:720',
            movie_only=False, no_extras=True, extras_audio_bitrate='128k',
            main_audio_bitrate='640k', commentary_audio_bitrate='128k')
        target_available = 5 * 1073741824 - 200 * 1048576
        self.assertEqual(b['extras_estimated_mb'], 0.0)
        self.assertEqual(b['extras_original_mb'], 0.0)
        self.assertEqual(b['extras_details'], {})
        self.assertEqual(b['menu_size_mb'], 7.0)
        self.assertEqual(b['available_bytes'], target_available - 7 * 1048576)

    def test_movie_only_ignores_menus_extras_and_uses_first_playlist_duration(self):
        inv = {'clips': {
            'm1': _clip(duration=300),
            'm2': _clip(duration=700),
            'e1': _clip(duration=100, height=1080, size_mb=500),
            'mc': _clip(duration=20, size_mb=100),
        }}
        clf = {
            'main_movie': ['p0', 'p1'], 'extras': ['e'], 'menus': ['menu'],
            'orphans': {}, 'details': {
                'p0': {'duration': 1000, 'clips': ['m1', 'm2']},
                'p1': {'duration': 950, 'clips': ['m1', 'm2']},
                'e': {'clips': ['e1']},
                'menu': {'clips': ['mc']},
            },
        }
        b = calculate_budget(
            inv, clf, target_gb=23, overhead_mb=200, extras_scale='1280:720',
            movie_only=True, no_extras=False, extras_audio_bitrate='128k',
            main_audio_bitrate='640k', commentary_audio_bitrate='128k')
        self.assertEqual(b['main_duration_sec'], 1000)
        self.assertEqual(b['available_bytes'], 23 * 1073741824 - 200 * 1048576)
        # Reporting still shows measured menu/extras sizes even in movie-only.
        self.assertEqual(b['menu_size_mb'], 100.0)
        self.assertGreater(b['extras_estimated_mb'], 0.0)

    def test_surgical_duration_uses_unique_clips(self):
        inv = {'clips': {
            'm1': _clip(duration=300, size_mb=100),
            'm2': _clip(duration=700, size_mb=200),
            'm3': _clip(duration=50, size_mb=10),
        }}
        clf = {
            'main_movie': ['p0', 'p1'], 'extras': [], 'menus': [],
            'orphans': {}, 'details': {
                'p0': {'duration': 1000, 'clips': ['m1', 'm2']},
                'p1': {'duration': 1050, 'clips': ['m1', 'm2', 'm3']},
            },
        }
        b = calculate_budget(
            inv, clf, target_gb=23, overhead_mb=200, extras_scale='1280:720',
            movie_only=False, no_extras=False, extras_audio_bitrate='128k',
            main_audio_bitrate='640k', commentary_audio_bitrate='128k')
        self.assertEqual(b['main_duration_sec'], 1050)

    def test_negative_available_clamps_bitrate_to_floor(self):
        inv = {'clips': {
            'm1': _clip(duration=100, size_mb=1),
            'big': _clip(duration=10, size_mb=50000),
        }}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': ['menu'],
            'orphans': {}, 'details': _details({'p0': ['m1'], 'menu': ['big']}),
        }
        b = calculate_budget(
            inv, clf, target_gb=1, overhead_mb=200, extras_scale='1280:720',
            movie_only=False, no_extras=False, extras_audio_bitrate='128k',
            main_audio_bitrate='640k', commentary_audio_bitrate='128k')
        self.assertLess(b['available_bytes'], 0)
        self.assertEqual(b['main_bitrate'], 1000000)

    def test_format_summary_and_cli_helpers(self):
        inv = {'clips': {'m1': _clip(duration=3600)}}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': [], 'orphans': {},
            'details': {'p0': {'duration': 3600, 'clips': ['m1']}},
        }
        b = calculate_budget(
            inv, clf, target_gb=23, overhead_mb=200, extras_scale='1280:720',
            movie_only=True, no_extras=False, extras_audio_bitrate='128k',
            main_audio_bitrate='640k', commentary_audio_bitrate='128k')
        text = format_summary(b)
        self.assertIn('  Target:            23 GB', text)
        self.assertIn('  Main duration:     1h0m', text)
        self.assertEqual(len(text.splitlines()), 8)

        with tempfile.TemporaryDirectory() as d:
            inv_f = Path(d) / 'inv.json'
            clf_f = Path(d) / 'clf.json'
            inv_f.write_text(json.dumps(inv))
            clf_f.write_text(json.dumps(clf))
            r = subprocess.run(
                [sys.executable, str(REPO_ROOT / 'bd_shrink' / 'budget.py'),
                 'budget', str(inv_f), str(clf_f), '23', '200', '1280:720',
                 'True', 'False', '128k', '640k', '128k'],
                capture_output=True, text=True, check=True)
            parsed = json.loads(r.stdout)
            self.assertEqual(parsed['main_bitrate'], b['main_bitrate'])
            r2 = subprocess.run(
                [sys.executable, str(REPO_ROOT / 'bd_shrink' / 'budget.py'),
                 'mbps', str(b['main_bitrate'])],
                capture_output=True, text=True, check=True)
            self.assertEqual(float(r2.stdout.strip()),
                             round(b['main_bitrate'] / 1000000, 2))


if __name__ == '__main__':
    unittest.main()
