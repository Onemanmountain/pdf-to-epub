"""Public v0.6.5 configuration template, GUI, and PowerShell entrypoint parity tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import gui
from engine.v060.cloud_client import OpenAICompatClient
from engine.v060.review_config import resolve_review


REPO = Path(__file__).resolve().parents[1]
EXAMPLE_CONFIG = REPO / 'review_config.openai_compat.example.json'
SHELL = shutil.which('pwsh') or shutil.which('powershell')


class PublicEntrypointTests(unittest.TestCase):
    def test_openai_compat_example_config_requires_env_key_and_resolves_plan_a_shape(self):
        self.assertTrue(EXAMPLE_CONFIG.is_file())
        settings = resolve_review(EXAMPLE_CONFIG)
        cleaned = {k: v for k, v in os.environ.items() if k != 'OPENAI_API_KEY'}
        with patch.dict(os.environ, cleaned, clear=True):
            with self.assertRaisesRegex(ValueError, 'api_key'):
                OpenAICompatClient('openai_compat', base_url=settings['base_url'],
                                   api_key_env=settings['api_key_env'])
        self.assertEqual(settings['provider'], 'openai_compat')
        self.assertTrue(settings['global_toc'])
        self.assertEqual(settings['max_workers'], 3)
        self.assertEqual(settings['api_key_env'], 'OPENAI_API_KEY')
        self.assertEqual(settings['text_screen']['provider'], 'openai_compat')
        self.assertEqual(settings['text_screen']['min_confidence'], 'high')
        self.assertEqual(settings['text_screen']['max_candidates'], 200)

    def test_gui_supports_openai_compat_text_screen_and_max_workers_with_file_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                gui.build_command(input_folder=tmp, review='openai_compat', max_calls=4, output_token_budget=8192)
            with self.assertRaises(ValueError):
                gui.build_command(input_folder=tmp, max_workers=9)
            with patch.dict(os.environ, {'OPENAI_API_KEY': 'sk-fixture-test-key'}):
                cmd = gui.build_command(input_folder=tmp, review='openai_compat',
                                        review_config=str(EXAMPLE_CONFIG), text_screen=True, max_workers=3)
            self.assertEqual(cmd[cmd.index('--review') + 1], 'openai_compat')
            self.assertIn('--text-screen', cmd)
            self.assertEqual(cmd[cmd.index('--max-workers') + 1], '3')

    @unittest.skipUnless(SHELL, 'PowerShell unavailable')
    def test_powershell_supports_openai_compat_and_phase2_flags_with_file_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = [SHELL, '-NoProfile', '-File', str(REPO / 'scripts/pdf-to-epub.ps1'),
                    '-InputFolder', tmp, '-DryRun']
            denied = subprocess.run(base + ['-Review', 'openai_compat'],
                                    capture_output=True, encoding='utf-8', errors='replace', timeout=30)
            self.assertNotEqual(denied.returncode, 0)
            conflict = subprocess.run(base + ['-ReviewConfig', str(EXAMPLE_CONFIG), '-TextScreen', '-NoTextScreen'],
                                      capture_output=True, encoding='utf-8', errors='replace', timeout=30)
            self.assertNotEqual(conflict.returncode, 0)

            env = dict(os.environ, OPENAI_API_KEY='sk-fixture-test-key')
            allowed = subprocess.run(
                base + [
                    '-ReviewConfig', str(EXAMPLE_CONFIG),
                    '-Review', 'openai_compat',
                    '-TextScreen',
                    '-MaxWorkers', '3',
                    '-ScreenMinConfidence', 'high',
                    '-ScreenMaxCandidates', '0',
                ],
                capture_output=True, encoding='utf-8', errors='replace', env=env, timeout=30,
            )
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            args = json.loads(allowed.stdout.lstrip('\ufeff'))['arguments']
            self.assertEqual(args[args.index('--review') + 1], 'openai_compat')
            self.assertIn('--text-screen', args)
            self.assertEqual(args[args.index('--max-workers') + 1], '3')
            self.assertEqual(args[args.index('--screen-min-confidence') + 1], 'high')
            self.assertEqual(args[args.index('--screen-max-candidates') + 1], '0')


if __name__ == '__main__':
    unittest.main()
