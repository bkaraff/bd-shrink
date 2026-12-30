import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / 'bd_shrink.sh'


def _tool(name):
    return shutil.which(name) is not None


class SmokeTests(unittest.TestCase):
    def _make_movie(self, root):
        movie = root / 'clip.mkv'
        subprocess.run([
            'ffmpeg', '-y', '-v', 'error',
            '-f', 'lavfi', '-i', 'color=c=black:s=160x120:r=10:d=35',
            '-f', 'lavfi', '-i', 'sine=frequency=440:duration=35',
            '-c:v', 'libx264', '-preset', 'ultrafast',
            '-c:a', 'ac3', '-shortest', str(movie),
        ], check=True)
        return movie

    def _base_env(self, root):
        home = root / 'home'
        home.mkdir(exist_ok=True)
        bin_dir = root / 'bin'
        bin_dir.mkdir(exist_ok=True)
        # Stub tsMuxeR so check_deps passes; dry-run never calls it.
        stub = bin_dir / 'tsMuxeR'
        stub.write_text('#!/bin/sh\nexit 0\n')
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        env = dict(os.environ)
        env['HOME'] = str(home)
        env['PATH'] = f"{bin_dir}:{env.get('PATH', '')}"
        return env

    def _run_dry_run(self, script_path, movie, out, env):
        r = subprocess.run([
            'bash', str(script_path), '-s', str(movie), '-o', str(out),
            '-t', '23', '-n', '-f',
        ], capture_output=True, text=True, env=env, timeout=120)
        return r

    @unittest.skipUnless(_tool('ffmpeg') and _tool('ffprobe'),
                         'ffmpeg/ffprobe required for integration smoke test')
    def test_mkv_dry_run(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            env = self._base_env(root)
            movie = self._make_movie(root)
            out = root / 'out'
            r = self._run_dry_run(SCRIPT, movie, out, env)
            self.assertEqual(r.returncode, 0, msg=r.stdout + '\n' + r.stderr)
            self._assert_work_outputs(Path(str(out) + '.work'), r.stdout)

    @unittest.skipUnless(_tool('ffmpeg') and _tool('ffprobe'),
                         'ffmpeg/ffprobe required for integration smoke test')
    def test_existing_parent_autonames_without_force(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            env = self._base_env(root)
            movie = self._make_movie(root)
            parent = root / 'Videos'
            parent.mkdir()
            out = parent / 'clip'
            r = subprocess.run([
                'bash', str(SCRIPT), '-s', str(movie), '-o', str(parent),
                '-t', '23', '-n',
            ], capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual(r.returncode, 0, msg=r.stdout + '\n' + r.stderr)
            self.assertIn(f'Output directory is a parent folder — creating {out}',
                          r.stdout)
            self._assert_work_outputs(Path(str(out) + '.work'), r.stdout)
            self.assertFalse(out.exists(), 'dry-run must not create output')

    @unittest.skipUnless(_tool('ffmpeg') and _tool('ffprobe'),
                         'ffmpeg/ffprobe required for integration smoke test')
    def test_symlinked_script_dry_run(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            env = self._base_env(root)
            movie = self._make_movie(root)
            link_dir = root / 'link'
            link_dir.mkdir()
            link = link_dir / 'bd_shrink.sh'
            link.symlink_to(SCRIPT)
            out = root / 'out-link'
            r = self._run_dry_run(link, movie, out, env)
            self.assertEqual(r.returncode, 0, msg=r.stdout + '\n' + r.stderr)
            self._assert_work_outputs(Path(str(out) + '.work'), r.stdout)

    def test_standalone_copy_fails_with_clear_error(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            copy_path = root / 'bd_shrink.sh'
            shutil.copy2(SCRIPT, copy_path)
            movie = root / 'clip.mkv'
            movie.write_bytes(b'not real media')
            env = dict(os.environ)
            env['HOME'] = str(root / 'home')
            r = subprocess.run([
                'bash', str(copy_path), '-s', str(movie),
                '-o', str(root / 'out'), '-n', '-f',
            ], capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(r.returncode, 1, msg=r.stdout + '\n' + r.stderr)
            self.assertIn('Python package directory missing', r.stderr)
            self.assertIn(str(root), r.stderr)

    def _assert_work_outputs(self, work, stdout):
        inv = json.loads((work / 'inventory.json').read_text())
        clf = json.loads((work / 'classify.json').read_text())
        budget = json.loads((work / 'budget.json').read_text())
        self.assertIn('00000', inv['clips'])
        self.assertEqual(clf['main_movie'], ['00000.mpls'])
        self.assertGreater(budget['main_bitrate'], 0)
        self.assertIn('Dry run complete', stdout)


if __name__ == '__main__':
    unittest.main()
