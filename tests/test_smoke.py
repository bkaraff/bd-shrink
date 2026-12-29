import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / 'bd_shrink.sh'


def _tool(name):
    return shutil.which(name) is not None


@unittest.skipUnless(_tool('ffmpeg') and _tool('ffprobe'),
                     'ffmpeg/ffprobe required for integration smoke test')
class SmokeTests(unittest.TestCase):
    def test_mkv_dry_run(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            home = root / 'home'
            home.mkdir()
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            # Stub tsMuxeR so check_deps passes; dry-run never calls it.
            stub = bin_dir / 'tsMuxeR'
            stub.write_text('#!/bin/sh\nexit 0\n')
            stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

            movie = root / 'clip.mkv'
            subprocess.run([
                'ffmpeg', '-y', '-v', 'error',
                '-f', 'lavfi', '-i', 'color=c=black:s=160x120:r=10:d=35',
                '-f', 'lavfi', '-i', 'sine=frequency=440:duration=35',
                '-c:v', 'libx264', '-preset', 'ultrafast',
                '-c:a', 'ac3', '-shortest', str(movie),
            ], check=True)
            out = root / 'out'
            env = dict(os.environ)
            env['HOME'] = str(home)
            env['PATH'] = f"{bin_dir}:{env.get('PATH', '')}"
            r = subprocess.run([
                'bash', str(SCRIPT), '-s', str(movie), '-o', str(out),
                '-t', '23', '-n', '-f',
            ], capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual(r.returncode, 0, msg=r.stdout + '\n' + r.stderr)

            work = Path(str(out) + '.work')
            inv = json.loads((work / 'inventory.json').read_text())
            clf = json.loads((work / 'classify.json').read_text())
            budget = json.loads((work / 'budget.json').read_text())
            self.assertIn('00000', inv['clips'])
            self.assertEqual(clf['main_movie'], ['00000.mpls'])
            self.assertGreater(budget['main_bitrate'], 0)
            self.assertIn('Dry run complete', r.stdout)


if __name__ == '__main__':
    unittest.main()
