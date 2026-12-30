import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bd_shrink.budget import (
    MIB,
    calculate_budget,
    effective_audio_bitrate_bps,
    finalize_budget,
    format_report,
    format_summary,
    main_original_fits_budget,
    parse_video_bitrate_bps,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _clip(size_mb=100.0, duration=100.0, height=1080, audio=None,
          subtitles=None):
    return {
        'size_bytes': int(size_mb * 1048576),
        'size_mb': size_mb,
        'duration_sec': duration,
        'video': [{'height': height, 'width': 1920}],
        'audio': audio if audio is not None else [
            {'codec': 'ac3', 'bit_rate': 640000}
        ],
        'subtitles': subtitles if subtitles is not None else [],
    }


def _details(pls):
    return {name: {'clips': clips} for name, clips in pls.items()}


class BudgetTests(unittest.TestCase):
    def _pre(self, inv, clf, **kwargs):
        defaults = dict(
            extras_scale='1280:720', extras_crf=22,
            safety_margin_pct=2.0, movie_only=False, no_extras=False,
            extras_audio_bitrate='128k', main_audio_bitrate='640k',
            commentary_audio_bitrate='128k')
        defaults.update(kwargs)
        return calculate_budget(inv, clf, **defaults)

    def test_movie_only_default_target(self):
        inv = {'clips': {
            'm1': _clip(size_mb=20000, duration=3600),
            'e1': _clip(size_mb=5000, duration=100, height=1080),
            'mc': _clip(size_mb=100, duration=20, height=1080),
        }}
        clf = {
            'main_movie': ['00000.mpls'], 'extras': ['00001.mpls'],
            'menus': ['00002.mpls'], 'orphans': {},
            'details': {
                '00000.mpls': {'duration': 3600, 'clips': ['m1']},
                '00001.mpls': {'duration': 100, 'clips': ['e1']},
                '00002.mpls': {'duration': 20, 'clips': ['mc']},
            },
        }
        b = self._pre(inv, clf, movie_only=True)

        target_bytes = 23500 * MIB
        safety = int(target_bytes * 2.0 / 100.0)
        overhead = int(32.0 * MIB)
        usable = target_bytes - safety - overhead
        audio_est = int(640000 * 3600 / 8)
        mux = 1.03
        elem_budget = (usable - 0 - 0) / mux - audio_est
        expected_bitrate = max(1_000_000, min(int(elem_budget * 8 / 3600),
                                               40_000_000))

        self.assertEqual(b['stage'], 'pre')
        self.assertEqual(b['target_mib'], 23500)
        self.assertEqual(b['target_bytes'], target_bytes)
        self.assertEqual(b['safety_margin_bytes'], safety)
        self.assertEqual(b['overhead_bytes'], overhead)
        self.assertEqual(b['usable_bytes'], usable)
        self.assertEqual(b['menu_size_mb'], 0.0)
        self.assertEqual(b['extras_estimated_mb'], 0.0)
        self.assertEqual(b['main_duration_sec'], 3600)
        self.assertEqual(b['main_duration_str'], '1h0m')
        self.assertEqual(b['main_audio_estimated_mb'], round(audio_est / MIB, 1))
        self.assertEqual(b['main_available_mb'], round(elem_budget / MIB, 1))
        self.assertEqual(b['available_bytes'], int(elem_budget))
        self.assertEqual(b['main_bitrate'], expected_bitrate)
        self.assertEqual(b['main_bitrate_mbps'], round(expected_bitrate / 1e6, 2))
        self.assertEqual(b['main_maxrate'], min(int(expected_bitrate * 1.1), 40_000_000))
        self.assertEqual(b['main_bufsize'], min(int(expected_bitrate * 1.5), 30_000_000))
        self.assertEqual(b['commentary_bitrate'], 128)
        self.assertTrue(any('capped at 40.00 Mbps' in w for w in b['warnings']))

    def test_target_gib_override(self):
        inv = {'clips': {'m1': _clip(duration=1000)}}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': [], 'orphans': {},
            'details': {'p0': {'duration': 1000, 'clips': ['m1']}},
        }
        b = self._pre(inv, clf, target_gib=10)
        self.assertEqual(b['target_mib'], 10240)
        self.assertEqual(b['target_gib'], 10.0)
        self.assertEqual(b['target_bytes'], 10240 * MIB)

    def test_surgical_extras_menus_and_orphans(self):
        inv = {'clips': {
            'm1': _clip(size_mb=5000, duration=1000,
                        audio=[{'codec': 'ac3', 'bit_rate': 448000}],
                        subtitles=[{'codec': 'hdmv_pgs'}]),
            'e_hd': _clip(size_mb=600, duration=100, height=1080,
                          audio=[{'codec': 'ac3', 'bit_rate': 448000}]),
            'e_sd': _clip(size_mb=300, duration=100, height=480,
                          audio=[{'codec': 'ac3', 'bit_rate': 192000}]),
            'mc': _clip(size_mb=7, duration=20, height=1080),
            'oc': _clip(size_mb=5, duration=5, height=720),
        }}
        clf = {
            'main_movie': ['00000.mpls'], 'extras': ['00001.mpls'],
            'menus': ['00002.mpls'], 'orphans': {'oc': {'size_mb': 5}},
            'details': {
                '00000.mpls': {'duration': 1000, 'clips': ['m1']},
                '00001.mpls': {'duration': 100, 'clips': ['e_hd', 'e_sd']},
                '00002.mpls': {'duration': 20, 'clips': ['mc']},
            },
        }
        b = self._pre(inv, clf)

        target_bytes = 23500 * MIB
        usable = target_bytes - int(target_bytes * 0.02) - int(32 * MIB)
        audio_est = int(448000 * 1000 / 8)
        sub_est = int(1 * 50_000 * 1000 / 8)
        e_hd_elem = 100 * (3_000_000 + 448000) / 8
        e_hd_final = e_hd_elem * 1.03
        extras_final = e_hd_final + 300 * MIB
        menu_used = 12 * MIB
        video_budget = (usable - menu_used - extras_final) / 1.03 - audio_est - sub_est
        expected_bitrate = max(1_000_000, min(int(video_budget * 8 / 1000),
                                               40_000_000))

        self.assertEqual(b['menu_size_mb'], 12.0)
        self.assertEqual(b['extras_original_mb'], 900.0)
        self.assertEqual(b['extras_estimated_mb'], round(extras_final / MIB, 1))
        self.assertEqual(b['main_audio_estimated_mb'], round(audio_est / MIB, 1))
        self.assertEqual(b['main_subs_estimated_mb'], round(sub_est / MIB, 1))
        self.assertEqual(b['available_bytes'], int(video_budget))
        self.assertEqual(b['main_bitrate'], expected_bitrate)

        hd = b['extras_details']['e_hd']
        self.assertTrue(hd['will_reencode'])
        self.assertTrue(hd['is_hd'])
        self.assertEqual(hd['estimated_video_bitrate'], 3_000_000)
        self.assertEqual(hd['estimated_mb'], round(e_hd_final / MIB, 1))
        sd = b['extras_details']['e_sd']
        self.assertFalse(sd['will_reencode'])
        self.assertFalse(sd['is_hd'])
        self.assertEqual(sd['estimated_mb'], 300.0)

    def test_extras_crf_and_scale_wired_into_estimate(self):
        inv = {'clips': {
            'm1': _clip(duration=1000),
            'e1': _clip(duration=100, height=1080, audio=[]),
        }}
        clf = {
            'main_movie': ['p0'], 'extras': ['p1'], 'menus': [], 'orphans': {},
            'details': _details({'p0': ['m1'], 'p1': ['e1']}),
        }
        base = self._pre(inv, clf)
        self.assertEqual(base['extras_details']['e1']['estimated_video_bitrate'],
                         3_000_000)

        lower_crf = self._pre(inv, clf, extras_crf=16)
        self.assertEqual(
            lower_crf['extras_details']['e1']['estimated_video_bitrate'],
            6_000_000)

        scaled = self._pre(inv, clf, extras_scale='640:360')
        self.assertEqual(scaled['extras_details']['e1']['estimated_video_bitrate'],
                         750_000)
        self.assertGreater(base['extras_estimated_mb'],
                           scaled['extras_estimated_mb'])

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
        b = self._pre(inv, clf, target_gib=5, no_extras=True)
        target_bytes = 5 * 1024 * MIB
        usable = target_bytes - int(target_bytes * 0.02) - int(32 * MIB)
        audio_est = int(640000 * 1000 / 8)
        video_budget = (usable - 7 * MIB) / 1.03 - audio_est
        self.assertEqual(b['extras_estimated_mb'], 0.0)
        self.assertEqual(b['extras_original_mb'], 0.0)
        self.assertEqual(b['extras_details'], {})
        self.assertEqual(b['menu_size_mb'], 7.0)
        self.assertEqual(b['available_bytes'], int(video_budget))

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
        b = self._pre(inv, clf, movie_only=True)
        usable = 23500 * MIB - int(23500 * MIB * 0.02) - int(32 * MIB)
        audio_est = int(640000 * 1000 / 8)
        video_budget = usable / 1.03 - audio_est
        self.assertEqual(b['main_duration_sec'], 1000)
        self.assertEqual(b['menu_size_mb'], 0.0)
        self.assertEqual(b['extras_estimated_mb'], 0.0)
        self.assertEqual(b['available_bytes'], int(video_budget))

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
        b = self._pre(inv, clf)
        self.assertEqual(b['main_duration_sec'], 1050)

    def test_negative_available_clamps_bitrate_and_warns(self):
        inv = {'clips': {
            'm1': _clip(duration=100, size_mb=1),
            'big': _clip(duration=10, size_mb=50000),
        }}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': ['menu'],
            'orphans': {}, 'details': _details({'p0': ['m1'], 'menu': ['big']}),
        }
        b = self._pre(inv, clf, target_gib=1)
        self.assertLess(b['available_bytes'], 0)
        self.assertEqual(b['main_bitrate'], 1_000_000)
        self.assertTrue(b['warnings'])

    def test_overhead_and_safety_margin_overrides(self):
        inv = {'clips': {'m1': _clip(duration=1000)}}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': [], 'orphans': {},
            'details': {'p0': {'duration': 1000, 'clips': ['m1']}},
        }
        b = self._pre(inv, clf, target_gib=10, safety_margin_pct=0,
                      fixed_overhead_mib=100)
        self.assertEqual(b['safety_margin_bytes'], 0)
        self.assertEqual(b['overhead_bytes'], 100 * MIB)
        self.assertEqual(b['usable_bytes'], 10240 * MIB - 100 * MIB)

    def test_finalize_budget_measured(self):
        inv = {'clips': {
            'm1': _clip(size_mb=5000, duration=1000,
                        audio=[{'codec': 'ac3', 'bit_rate': 448000}]),
            'e_hd': _clip(size_mb=600, duration=100,
                          audio=[{'codec': 'ac3', 'bit_rate': 448000}]),
            'e_sd': _clip(size_mb=300, duration=100, height=480),
            'mc': _clip(size_mb=7, duration=20, height=1080),
        }}
        clf = {
            'main_movie': ['p0'], 'extras': ['p1'], 'menus': ['menu'],
            'orphans': {}, 'details': {
                'p0': {'duration': 1000, 'clips': ['m1']},
                'p1': {'duration': 100, 'clips': ['e_hd', 'e_sd']},
                'menu': {'duration': 20, 'clips': ['mc']},
            },
        }
        pre = self._pre(inv, clf)
        measured = {
            'extras_encoded_elementary_bytes': 50 * MIB,
            'main_audio_bytes': 40 * MIB,
            'main_sub_bytes': 5 * MIB,
        }
        final = finalize_budget(pre, inv, clf, measured)

        target_bytes = 23500 * MIB
        usable = target_bytes - int(target_bytes * 0.02) - int(32 * MIB)
        menu = 7 * MIB
        extras_final = 300 * MIB + (50 * MIB) * 1.03
        main_other = 45 * MIB
        video_budget = (usable - menu - extras_final) / 1.03 - main_other
        expected_bitrate = max(1_000_000, min(int(video_budget * 8 / 1000),
                                               40_000_000))

        self.assertEqual(final['stage'], 'final')
        self.assertEqual(final['pre_budget_main_bitrate'], pre['main_bitrate'])
        self.assertEqual(final['menu_size_mb'], 7.0)
        self.assertEqual(final['extras_encoded_elementary_mb'], 50.0)
        self.assertEqual(final['extras_copied_mb'], 300.0)
        self.assertEqual(final['extras_estimated_mb'],
                         round(extras_final / MIB, 1))
        self.assertEqual(final['main_audio_measured_mb'], 40.0)
        self.assertEqual(final['main_subs_measured_mb'], 5.0)
        self.assertEqual(final['available_bytes'], int(video_budget))
        self.assertEqual(final['main_bitrate'], expected_bitrate)
        self.assertEqual(final['main_maxrate'],
                         min(int(expected_bitrate * 1.1), 40_000_000))
        self.assertEqual(final['main_bufsize'],
                         min(int(expected_bitrate * 1.5), 30_000_000))
        self.assertLessEqual(final['estimated_output_bytes'], target_bytes)

    def test_finalize_no_extras_and_movie_only(self):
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
        inv_size = {'clips': {
            'm1': _clip(duration=1000),
            'e1': _clip(duration=100, height=1080, size_mb=600),
            'mc': _clip(duration=20, size_mb=7),
        }}
        pre_no = self._pre(inv_size, clf, no_extras=True)
        final_no = finalize_budget(pre_no, inv_size, clf, {
            'extras_encoded_elementary_bytes': 99 * MIB,
            'main_audio_bytes': 10 * MIB,
            'main_sub_bytes': 0,
        })
        self.assertEqual(final_no['extras_estimated_mb'], 0.0)
        self.assertEqual(final_no['menu_size_mb'], 7.0)

        pre_mo = self._pre(inv_size, clf, movie_only=True)
        final_mo = finalize_budget(pre_mo, inv_size, clf, {
            'extras_encoded_elementary_bytes': 99 * MIB,
            'main_audio_bytes': 10 * MIB,
            'main_sub_bytes': 0,
        })
        self.assertEqual(final_mo['menu_size_mb'], 0.0)
        self.assertEqual(final_mo['extras_estimated_mb'], 0.0)

    def test_finalize_floor_warning(self):
        inv = {'clips': {'m1': _clip(duration=1000)}}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': [], 'orphans': {},
            'details': {'p0': {'duration': 1000, 'clips': ['m1']}},
        }
        pre = self._pre(inv, clf, target_gib=1)
        final = finalize_budget(pre, inv, clf, {
            'extras_encoded_elementary_bytes': 0,
            'main_audio_bytes': 900 * MIB,
            'main_sub_bytes': 0,
        })
        self.assertEqual(final['main_bitrate'], 1_000_000)
        self.assertTrue(any('floor' in w for w in final['warnings']))

    def test_movie_only_uses_encoded_clip_durations(self):
        inv = {'clips': {
            'm1': _clip(duration=300),
            'm2': _clip(duration=700),
        }}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': [], 'orphans': {},
            'details': {'p0': {'duration': 950, 'clips': ['m1', 'm2']}},
        }
        b = self._pre(inv, clf, movie_only=True)
        self.assertEqual(b['main_duration_sec'], 1000)

    def test_main_original_fits_and_keep_original_finalize(self):
        inv = {'clips': {
            'm1': _clip(size_mb=1000, duration=1000),
            'e1': _clip(size_mb=100, duration=100, height=1080),
            'mc': _clip(size_mb=7, duration=20),
        }}
        clf = {
            'main_movie': ['p0'], 'extras': ['p1'], 'menus': ['menu'],
            'orphans': {}, 'details': _details({
                'p0': ['m1'], 'p1': ['e1'], 'menu': ['mc'],
            }),
        }
        pre = self._pre(inv, clf)
        self.assertTrue(main_original_fits_budget(pre, inv, clf, 10 * MIB))
        self.assertFalse(main_original_fits_budget(
            self._pre(inv, clf, movie_only=True), inv, clf, 10 * MIB))
        self.assertFalse(main_original_fits_budget(
            self._pre(inv, clf, fixed_bitrate_bps=12_000_000), inv, clf, 10 * MIB))

        final = finalize_budget(pre, inv, clf, {
            'extras_encoded_elementary_bytes': 10 * MIB,
            'main_audio_bytes': 19 * MIB,
            'main_sub_bytes': 1 * MIB,
        }, keep_original_main=True)
        self.assertTrue(final['keep_original_main'])
        self.assertEqual(final['main_bitrate'], 0)
        self.assertEqual(final['main_original_copied_mb'], 1000.0)
        usable = 23500 * MIB - int(23500 * MIB * 0.02) - int(32 * MIB)
        extras_final = 10 * MIB * 1.03
        expected_est = int(32 * MIB + 7 * MIB + extras_final + 1000 * MIB)
        self.assertEqual(final['estimated_output_bytes'], expected_est)
        self.assertEqual(final['available_bytes'],
                         int(usable - 7 * MIB - extras_final))
        self.assertIn('Main video:        original copy', format_summary(final))

        huge = {'clips': {'m1': _clip(size_mb=30000, duration=1000)}}
        huge_clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': [], 'orphans': {},
            'details': {'p0': {'duration': 1000, 'clips': ['m1']}},
        }
        huge_pre = self._pre(huge, huge_clf)
        self.assertFalse(main_original_fits_budget(
            huge_pre, huge, huge_clf, 10 * MIB))

    def test_fixed_overrides_budget_and_finalize(self):
        inv = {'clips': {'m1': _clip(duration=1000)}}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': [], 'orphans': {},
            'details': {'p0': {'duration': 1000, 'clips': ['m1']}},
        }
        pre = self._pre(inv, clf, fixed_bitrate_bps=12_000_000)
        self.assertEqual(pre['main_bitrate'], 12_000_000)
        self.assertEqual(pre['main_maxrate'], int(12_000_000 * 1.1))
        self.assertEqual(pre['main_bufsize'], int(12_000_000 * 1.5))
        self.assertTrue(any('Fixed bitrate override' in w for w in pre['warnings']))
        final = finalize_budget(pre, inv, clf, {
            'extras_encoded_elementary_bytes': 0,
            'main_audio_bytes': 100 * MIB,
            'main_sub_bytes': 0,
        })
        self.assertEqual(final['main_bitrate'], 12_000_000)
        self.assertTrue(any('Fixed bitrate override' in w for w in final['warnings']))

        pre_crf = self._pre(inv, clf, fixed_crf=20)
        self.assertEqual(pre_crf['fixed_crf'], 20)
        self.assertTrue(any('Fixed CRF override' in w for w in pre_crf['warnings']))
        final_crf = finalize_budget(pre_crf, inv, clf, {
            'extras_encoded_elementary_bytes': 0,
            'main_audio_bytes': 0,
            'main_sub_bytes': 0,
        })
        self.assertEqual(final_crf['fixed_crf'], 20)
        self.assertTrue(any('Fixed CRF override' in w for w in final_crf['warnings']))

        self.assertEqual(parse_video_bitrate_bps('15000'), 15_000_000)
        self.assertEqual(parse_video_bitrate_bps('15000k'), 15_000_000)

        with tempfile.TemporaryDirectory() as d:
            inv_f = Path(d) / 'inv.json'
            clf_f = Path(d) / 'clf.json'
            inv_f.write_text(json.dumps(inv))
            clf_f.write_text(json.dumps(clf))
            r = subprocess.run(
                [sys.executable, str(REPO_ROOT / 'bd_shrink' / 'budget.py'),
                 'budget', str(inv_f), str(clf_f),
                 '--fixed-bitrate', '12000k'],
                capture_output=True, text=True, check=True)
            parsed = json.loads(r.stdout)
            self.assertEqual(parsed['main_bitrate'], 12_000_000)

    def test_effective_audio_bitrate_policy(self):
        self.assertEqual(
            effective_audio_bitrate_bps({'codec': 'ac3', 'bit_rate': 448000},
                                        640000, False),
            (448000, False))
        self.assertEqual(
            effective_audio_bitrate_bps({'codec': 'truehd', 'bit_rate': 0},
                                        640000, False),
            (2000000, False))
        self.assertEqual(
            effective_audio_bitrate_bps({'codec': 'ac3', 'bit_rate': 448000},
                                        640000, True),
            (448000, False))
        self.assertEqual(
            effective_audio_bitrate_bps({'codec': 'ac3', 'bit_rate': 448000},
                                        128000, True),
            (128000, True))
        self.assertEqual(
            effective_audio_bitrate_bps({'codec': 'truehd', 'bit_rate': 0},
                                        640000, True),
            (640000, True))
        self.assertEqual(
            effective_audio_bitrate_bps({'codec': 'dts', 'bit_rate': 1509000},
                                        640000, True),
            (640000, True))
        self.assertEqual(
            effective_audio_bitrate_bps({'codec': 'aac', 'bit_rate': 256000},
                                        128000, True),
            (128000, True))
        self.assertEqual(
            effective_audio_bitrate_bps({'codec': 'ac3', 'bit_rate': 0},
                                        640000, True),
            (640000, True))

    def test_reencode_audio_prebudget(self):
        inv = {'clips': {
            'm1': _clip(duration=1000, audio=[
                {'codec': 'truehd', 'bit_rate': 0},
                {'codec': 'ac3', 'bit_rate': 448000},
            ]),
            'e1': _clip(duration=100, height=1080, audio=[
                {'codec': 'truehd', 'bit_rate': 0},
                {'codec': 'dts', 'bit_rate': 1509000},
            ]),
        }}
        clf = {
            'main_movie': ['p0'], 'extras': ['p1'], 'menus': [], 'orphans': {},
            'details': {
                'p0': {'duration': 1000, 'clips': ['m1']},
                'p1': {'duration': 100, 'clips': ['e1']},
            },
        }
        copy_b = self._pre(inv, clf)
        re_b = self._pre(inv, clf, reencode_audio=True)
        self.assertFalse(copy_b['reencode_audio'])
        self.assertTrue(re_b['reencode_audio'])
        self.assertEqual(re_b['audio_mode'], 'reencode')
        self.assertIn('Audio mode:        reencode', format_summary(re_b))
        self.assertIn('Audio mode:        passthrough', format_summary(copy_b))

        # Main audio: truehd -> 640k primary, ac3 448k -> 128k commentary
        expected_main_audio = int((640000 + 128000) * 1000 / 8)
        self.assertEqual(re_b['main_audio_estimated_mb'],
                         round(expected_main_audio / MIB, 1))
        self.assertEqual(re_b['commentary_tracks'], 1)
        self.assertGreater(copy_b['main_audio_estimated_mb'],
                           re_b['main_audio_estimated_mb'])

        # Extras: both tracks reencoded to 128k each
        expected_extras_elem = (100 * (3_000_000 + 2 * 128000) / 8) * 1.03
        self.assertEqual(re_b['extras_estimated_mb'],
                         round(expected_extras_elem / MIB, 1))
        self.assertLess(re_b['extras_estimated_mb'],
                        copy_b['extras_estimated_mb'])

        # CLI flag
        with tempfile.TemporaryDirectory() as d:
            inv_f = Path(d) / 'inv.json'
            clf_f = Path(d) / 'clf.json'
            inv_f.write_text(json.dumps(inv))
            clf_f.write_text(json.dumps(clf))
            r = subprocess.run(
                [sys.executable, str(REPO_ROOT / 'bd_shrink' / 'budget.py'),
                 'budget', str(inv_f), str(clf_f), '--reencode-audio',
                 '--extras-ab', '128k', '--main-audio', '640k',
                 '--commentary-ab', '128k'],
                capture_output=True, text=True, check=True)
            parsed = json.loads(r.stdout)
            self.assertTrue(parsed['reencode_audio'])
            self.assertEqual(parsed['main_audio_estimated_mb'],
                             re_b['main_audio_estimated_mb'])

    def test_format_summary_report_and_cli(self):
        inv = {'clips': {'m1': _clip(duration=3600)}}
        clf = {
            'main_movie': ['p0'], 'extras': [], 'menus': [], 'orphans': {},
            'details': {'p0': {'duration': 3600, 'clips': ['m1']}},
        }
        b = self._pre(inv, clf, movie_only=True)
        text = format_summary(b)
        self.assertIn('Target:            22.95 GiB (23500 MiB)', text)
        self.assertIn('Main duration:     1h0m', text)
        self.assertIn('Main audio est:', text)

        final = finalize_budget(b, inv, clf, {
            'extras_encoded_elementary_bytes': 0,
            'main_audio_bytes': 10 * MIB,
            'main_sub_bytes': 0,
        })
        ftext = format_summary(final)
        self.assertIn('Main audio (meas):', ftext)
        self.assertNotIn('Main audio est:', ftext)

        rep_ok = format_report(final, final['target_bytes'])
        self.assertIn('Delta vs target:   +0.0 MiB', rep_ok)
        self.assertNotIn('WARNING', rep_ok)
        rep_over = format_report(final, final['target_bytes'] + 1024 * MIB)
        self.assertIn('WARNING: output exceeds target', rep_over)

        with tempfile.TemporaryDirectory() as d:
            inv_f = Path(d) / 'inv.json'
            clf_f = Path(d) / 'clf.json'
            inv_f.write_text(json.dumps(inv))
            clf_f.write_text(json.dumps(clf))
            r = subprocess.run(
                [sys.executable, str(REPO_ROOT / 'bd_shrink' / 'budget.py'),
                 'budget', str(inv_f), str(clf_f),
                 '--extras-scale', '1280:720', '--extras-crf', '22',
                 '--safety-margin', '2', '--movie-only'],
                capture_output=True, text=True, check=True)
            parsed = json.loads(r.stdout)
            self.assertEqual(parsed['target_mib'], 23500)
            self.assertEqual(parsed['main_bitrate'], b['main_bitrate'])
            r2 = subprocess.run(
                [sys.executable, str(REPO_ROOT / 'bd_shrink' / 'budget.py'),
                 'mbps', str(b['main_bitrate'])],
                capture_output=True, text=True, check=True)
            self.assertEqual(float(r2.stdout.strip()),
                             round(b['main_bitrate'] / 1e6, 2))


if __name__ == '__main__':
    unittest.main()
