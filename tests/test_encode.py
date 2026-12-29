import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bd_shrink import encode
from bd_shrink.budget import MIB, calculate_budget


class EncodeHelperTests(unittest.TestCase):
    def test_audio_ext(self):
        self.assertEqual(encode.audio_ext('ac3'), '.ac3')
        self.assertEqual(encode.audio_ext('eac3'), '.eac3')
        self.assertEqual(encode.audio_ext('dts'), '.dts')
        self.assertEqual(encode.audio_ext('truehd'), '.thd')
        self.assertEqual(encode.audio_ext('pcm_bluray'), '.wav')
        self.assertEqual(encode.audio_ext('unknown'), '.ac3')

    def test_sub_ext_and_format(self):
        for codec in ('subrip', 'srt', 'text'):
            self.assertEqual(encode.sub_ext(codec), 'srt')
            self.assertIsNone(encode.sub_format(codec))
        self.assertEqual(encode.sub_ext('hdmv_pgs'), 'sup')
        self.assertEqual(encode.sub_format('hdmv_pgs'), 'sup')

    def test_measure_stage_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            enc = Path(d)
            (enc / '00001_video.h264').write_bytes(b'v' * 100)
            (enc / '00001_audio_0.ac3').write_bytes(b'a' * 10)
            (enc / '00001_sub_0.sup').write_bytes(b's' * 5)
            (enc / '00002_video.h264').write_bytes(b'v' * 50)
            (enc / '00002_audio_0.ac3').write_bytes(b'a' * 20)
            (enc / '00002_sub_0.sup').write_bytes(b's' * 2)

            m = encode.measure_stage_outputs(str(enc), ['00001'], ['00002'])
            self.assertEqual(m, {
                'extras_encoded_elementary_bytes': 115,
                'main_audio_bytes': 20,
                'main_sub_bytes': 2,
            })
            m_mo = encode.measure_stage_outputs(
                str(enc), ['00001'], ['00002'], movie_only=True)
            self.assertEqual(m_mo['extras_encoded_elementary_bytes'], 0)
            m_no = encode.measure_stage_outputs(
                str(enc), ['00001'], ['00002'], no_extras=True)
            self.assertEqual(m_no['extras_encoded_elementary_bytes'], 0)


class EncodePipelineTests(unittest.TestCase):
    def _run_pipeline(self, main_size_mb=30000, pre_kwargs=None,
                      audio_streams_map=None):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        src = root / 'src'
        (src / 'STREAM').mkdir(parents=True)
        (src / 'STREAM' / '00001.m2ts').write_bytes(b'x')
        (src / 'STREAM' / '00002.m2ts').write_bytes(b'x')
        work = root / 'work'
        work.mkdir()
        enc = root / 'enc'
        enc.mkdir()
        clips_dir = root / 'clips'
        clips_dir.mkdir()
        if audio_streams_map is None:
            audio_streams_map = {
                cid: [{'codec_type': 'audio', 'codec_name': 'ac3',
                       'bit_rate': 448000, 'channels': 2}]
                for cid in ('00001', '00002')
            }
        for cid in ('00001', '00002'):
            (clips_dir / f'{cid}.json').write_text(json.dumps({
                'streams': audio_streams_map[cid],
            }))
        aud_counts = {
            cid: len([s for s in audio_streams_map[cid]
                      if s.get('codec_type') == 'audio'])
            for cid in ('00001', '00002')
        }
        (work / '.clip_precompute.txt').write_text(
            f"00001|{aud_counts['00001']}|0|1080|1920\n"
            f"00002|{aud_counts['00002']}|0|1080|1920\n")
        inv = {'clips': {
            '00001': {
                'size_bytes': 600 * MIB, 'size_mb': 600.0,
                'duration_sec': 100.0,
                'video': [{'height': 1080, 'width': 1920}],
                'audio': [{'codec': 'ac3', 'codec_name': 'ac3',
                           'bit_rate': 448000}],
                'subtitles': [],
            },
            '00002': {
                'size_bytes': main_size_mb * MIB, 'size_mb': main_size_mb,
                'duration_sec': 7200.0,
                'video': [{'height': 1080, 'width': 1920}],
                'audio': [{'codec': 'ac3', 'codec_name': 'ac3',
                           'bit_rate': 448000}],
                'subtitles': [],
            },
        }}
        clf = {
            'main_movie': ['00000.mpls'], 'extras': ['00001.mpls'],
            'menus': [], 'orphans': {},
            'details': {
                '00000.mpls': {'duration': 7200.0, 'clips': ['00002']},
                '00001.mpls': {'duration': 100.0, 'clips': ['00001']},
            },
        }
        kwargs = dict(
            extras_scale='1280:720', extras_crf=22,
            safety_margin_pct=2.0, movie_only=False, no_extras=False,
            extras_audio_bitrate='128k', main_audio_bitrate='640k',
            commentary_audio_bitrate='128k')
        kwargs.update(pre_kwargs or {})
        pre = calculate_budget(inv, clf, **kwargs)
        inv_file = root / 'inventory.json'
        inv_file.write_text(json.dumps(inv))
        (work / 'budget.json').write_text(json.dumps(pre))
        (work / 'classify.json').write_text(json.dumps(clf))

        calls = []

        class Result:
            def __init__(self):
                self.returncode = 0

        def fake_run(cmd, **kwargs):
            calls.append([str(x) for x in cmd])
            if '-passlogfile' in cmd:
                idx = cmd.index('-passlogfile')
                Path(str(cmd[idx + 1]) + '-0.log').write_text('log')
            if cmd and 'ffmpeg' in cmd[0]:
                for arg in cmd:
                    arg = str(arg)
                    if arg.startswith(str(enc)):
                        p = Path(arg)
                        if arg.endswith(('.h264', '.hevc')):
                            p.write_bytes(b'v' * 50_000)
                        elif arg.endswith(('.ac3', '.thd', '.wav', '.eac3', '.dts')):
                            p.write_bytes(b'a' * 20_000)
                        elif arg.endswith(('.sup', '.srt')):
                            p.write_bytes(b's' * 5_000)
            return Result()

        args = [
            str(src), 'false', str(enc), str(work), str(clips_dir),
            str(inv_file), 'bluray-compat=1', 'slow',
            str(pre['main_bitrate']), str(pre['main_maxrate']),
            str(pre['main_bufsize']), '640k', '128k', '128k',
            '22', '1280:720', '00001', '00002', 'false', 'false',
            'h264', '0', '2',
        ]
        stderr = io.StringIO()
        with mock.patch.object(encode.subprocess, 'run', side_effect=fake_run):
            with contextlib.redirect_stderr(stderr):
                encode.main(args)
        final = json.loads((work / 'budget.json').read_text())
        return {
            'root': root, 'calls': calls, 'pre': pre, 'final': final,
            'stderr': stderr.getvalue(), 'work': work, 'enc': enc,
        }

    def test_two_stage_final_budget_and_command_order(self):
        res = self._run_pipeline()
        calls = res['calls']
        pre = res['pre']
        final = res['final']
        work = res['work']
        self.assertEqual(final['stage'], 'final')
        self.assertNotEqual(final['main_bitrate'], pre['main_bitrate'])
        values = (work / '.budget_values.txt').read_text().splitlines()
        self.assertEqual(values, [
            str(final['main_bitrate']),
            str(final['main_maxrate']),
            str(final['main_bufsize']),
        ])
        self.assertIn('Final measured budget', res['stderr'])
        self.assertTrue(any('-c:a' in cmd and 'copy' in cmd for cmd in calls))

        audio_main_idx = None
        first_main_video_idx = None
        for i, cmd in enumerate(calls):
            joined = ' '.join(cmd)
            if '00002' in joined and '-c:a' in cmd and 'copy' in cmd:
                audio_main_idx = i
            if '-b:v' in cmd:
                if first_main_video_idx is None:
                    first_main_video_idx = i
                self.assertEqual(cmd[cmd.index('-b:v') + 1],
                                 str(final['main_bitrate']))
                if '-pass' in cmd and cmd[cmd.index('-pass') + 1] == '1':
                    continue
                self.assertIn('-maxrate', cmd)
                self.assertEqual(cmd[cmd.index('-maxrate') + 1],
                                 str(final['main_maxrate']))
                self.assertEqual(cmd[cmd.index('-bufsize') + 1],
                                 str(final['main_bufsize']))
        self.assertIsNotNone(audio_main_idx)
        self.assertIsNotNone(first_main_video_idx)
        self.assertLess(audio_main_idx, first_main_video_idx)

    def test_keep_original_main_skips_main_encode(self):
        res = self._run_pipeline(main_size_mb=1000)
        final = res['final']
        calls = res['calls']
        self.assertTrue(final['keep_original_main'])
        self.assertEqual(final['main_bitrate'], 0)
        self.assertIn('skipping main re-encode', res['stderr'])
        self.assertFalse(any('-b:v' in cmd for cmd in calls))
        self.assertFalse(any(
            '00002' in ' '.join(cmd) and '-c:a' in cmd for cmd in calls))
        values = (res['work'] / '.budget_values.txt').read_text().splitlines()
        self.assertEqual(values, ['0', '0', '0'])

    def test_fixed_crf_override_uses_crf_for_main(self):
        res = self._run_pipeline(pre_kwargs={'fixed_crf': 20})
        main_cmds = [cmd for cmd in res['calls']
                     if '00002' in ' '.join(cmd) and '-crf' in cmd]
        self.assertTrue(main_cmds)
        self.assertIn('20', main_cmds[0])
        self.assertFalse(any('-b:v' in cmd for cmd in res['calls']))

    def test_fixed_bitrate_override_used_for_main(self):
        res = self._run_pipeline(
            pre_kwargs={'fixed_bitrate_bps': 12_000_000})
        self.assertEqual(res['final']['main_bitrate'], 12_000_000)
        bitrate_cmds = [cmd for cmd in res['calls'] if '-b:v' in cmd]
        self.assertTrue(bitrate_cmds)
        for cmd in bitrate_cmds:
            self.assertEqual(cmd[cmd.index('-b:v') + 1], '12000000')

    def test_reencode_audio_commands_and_roles(self):
        streams = {
            '00001': [{'codec_type': 'audio', 'codec_name': 'ac3',
                       'bit_rate': 448000, 'channels': 2}],
            '00002': [
                {'codec_type': 'audio', 'codec_name': 'truehd',
                 'bit_rate': 0, 'channels': 8},
                {'codec_type': 'audio', 'codec_name': 'dts',
                 'bit_rate': 1509000, 'channels': 6},
            ],
        }
        res = self._run_pipeline(
            pre_kwargs={'reencode_audio': True},
            audio_streams_map=streams)
        calls = res['calls']
        self.assertTrue(res['final']['reencode_audio'])

        extras_audio = [cmd for cmd in calls
                        if '00001_audio_0.ac3' in ' '.join(cmd)]
        self.assertTrue(extras_audio)
        cmd = extras_audio[0]
        self.assertIn('-c:a', cmd)
        self.assertEqual(cmd[cmd.index('-c:a') + 1], 'ac3')
        self.assertEqual(cmd[cmd.index('-b:a') + 1], '128000')
        self.assertIn('-ar', cmd)
        self.assertIn('-f', cmd)

        main_audio = [cmd for cmd in calls
                      if '00002_audio_0.ac3' in ' '.join(cmd)]
        self.assertTrue(main_audio)
        cmd = main_audio[0]
        joined = ' '.join(cmd)
        self.assertIn('00002_audio_1.ac3', joined)
        self.assertEqual(cmd.count('-c:a'), 2)
        b_args = [cmd[i + 1] for i, x in enumerate(cmd) if x == '-b:a']
        self.assertEqual(b_args, ['640000', '128000'])
        self.assertIn('-ac', cmd)
        self.assertEqual(cmd[cmd.index('-ac') + 1], '6')
        self.assertNotIn('copy', cmd)


if __name__ == '__main__':
    unittest.main()
