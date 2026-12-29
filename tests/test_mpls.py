import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bd_shrink.mpls import parse_mpls, parse_playlist_dir

REPO_ROOT = Path(__file__).resolve().parents[1]


def _playitem(clip, codec, in_time, out_time):
    body = clip.encode('ascii') + codec.encode('ascii') + b'\x00' * 3
    body += struct.pack('>II', in_time, out_time)
    assert len(body) == 20
    return struct.pack('>H', len(body)) + body


def _subpath(clips):
    payload = b'\x00\x00\x00\x00' + struct.pack('>H', len(clips))
    for clip, codec in clips:
        body = clip.encode('ascii') + codec.encode('ascii') + b'\x00' * 11
        payload += struct.pack('>H', len(body)) + body
    return struct.pack('>I', len(payload)) + payload


def build_mpls(playitems, subpaths=(), marks=(), playlist_type=0):
    """Build a minimal MPLS matching the fields parse_mpls reads."""
    pl_header = b'\x00' * 6 + struct.pack('>HH', len(playitems), len(subpaths))
    pl_body = b''.join(_playitem(*p) for p in playitems)
    for sub in subpaths:
        pl_body += _subpath(sub)
    # AppInfoPlayList: 4-byte length, reserved byte, playlist_type byte
    appinfo = struct.pack('>I', 6) + b'\x00' + bytes([playlist_type])

    pl_offset = 20
    pl_section = pl_header + pl_body + appinfo
    pm_offset = pl_offset + len(pl_section)
    pm_header = b'\x00' * 6 + struct.pack('>H', len(marks))
    pm_body = b''
    for mark_type, ref, ticks in marks:
        pm_body += (b'\x00' + bytes([mark_type]) + struct.pack('>H', ref)
                    + struct.pack('>I', ticks) + b'\x00' * 6)
    pm_section = pm_header + pm_body

    header = b'MPLS' + b'\x00' * 4 + struct.pack('>II', pl_offset, pm_offset) + b'\x00' * 4
    return header + pl_section + pm_section


class MplsTests(unittest.TestCase):
    def test_parse_basic_playlist_and_chapters(self):
        data = build_mpls(
            playitems=[
                ('00001', 'M2TS', 0, 90000),          # 2.0 s
                ('00002', 'M2TS', 45000, 135000),     # 2.0 s
            ],
            marks=[
                (1, 0, 0),
                (1, 0, 45000),          # 1.0 s chapter
                (0, 0, 90000),          # non-chapter mark
                (1, 1, 180000),         # 4.0 s chapter
            ],
            playlist_type=0,
        )
        with tempfile.NamedTemporaryFile(suffix='.mpls', delete=False) as f:
            f.write(data)
            path = f.name
        try:
            parsed = parse_mpls(path)
        finally:
            os.unlink(path)

        self.assertIsNotNone(parsed)
        self.assertEqual([i['clip'] for i in parsed['playitems']], ['00001', '00002'])
        self.assertEqual([i['codec'] for i in parsed['playitems']], ['M2TS', 'M2TS'])
        self.assertAlmostEqual(parsed['duration'], 4.0)
        self.assertEqual(parsed['subpaths'], 0)
        self.assertEqual(parsed['chapters'], 3)
        self.assertEqual(parsed['chapter_times'], [0.0, 1.0, 4.0])
        self.assertEqual(parsed['playlist_type'], 0)

    def test_parse_menu_playlist_type(self):
        data = build_mpls([('00010', 'M2TS', 0, 45000)], playlist_type=1)
        with tempfile.NamedTemporaryFile(suffix='.mpls', delete=False) as f:
            f.write(data)
            path = f.name
        try:
            parsed = parse_mpls(path)
        finally:
            os.unlink(path)
        self.assertEqual(parsed['playlist_type'], 1)

    def test_subpath_clips_are_extracted_without_adding_duration(self):
        data = build_mpls(
            [('00001', 'M2TS', 0, 90000)],
            subpaths=[[('00002', 'M2TS'), ('00003', 'M2TS')]],
        )
        with tempfile.NamedTemporaryFile(suffix='.mpls', delete=False) as f:
            f.write(data)
            path = f.name
        try:
            parsed = parse_mpls(path)
        finally:
            os.unlink(path)
        clips = [i['clip'] for i in parsed['playitems']]
        self.assertEqual(clips, ['00001', '00002', '00003'])
        self.assertEqual(parsed['subpaths'], 1)
        self.assertAlmostEqual(parsed['duration'], 2.0)

    def test_invalid_mpls_returns_none(self):
        for bad in (b'', b'NOPE' + b'\x00' * 40, b'MPLS' + b'\x00' * 8):
            with tempfile.NamedTemporaryFile(suffix='.mpls', delete=False) as f:
                f.write(bad)
                path = f.name
            try:
                self.assertIsNone(parse_mpls(path))
            finally:
                os.unlink(path)

    def test_parse_playlist_dir_filters_and_skips_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, '00001.mpls').write_bytes(
                build_mpls([('00001', 'M2TS', 0, 90000)]))
            Path(d, '00002.txt').write_text('not a playlist')
            Path(d, '00003.mpls').write_bytes(b'bad data')
            result = parse_playlist_dir(d)
        self.assertEqual(list(result.keys()), ['00001.mpls'])

    def test_cli_prints_json(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, '00001.mpls').write_bytes(
                build_mpls([('00001', 'M2TS', 0, 90000)]))
            r = subprocess.run(
                [sys.executable, str(REPO_ROOT / 'bd_shrink' / 'mpls.py'), d],
                capture_output=True, text=True, check=True)
            data = json.loads(r.stdout)
        self.assertIn('00001.mpls', data)
        self.assertAlmostEqual(data['00001.mpls']['duration'], 2.0)


if __name__ == '__main__':
    unittest.main()
