"""Public v0.6.5 configuration template, GUI, and PowerShell entrypoint parity tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import gui
from engine.v060.cloud_client import OpenAICompatClient
from engine.v060.review_config import resolve_review
from engine.v060.text_screen import screen_book_text, verify_screen_findings
from tests.test_v060_entrypoints import fixture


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

    def test_gui_build_command_supports_optional_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {'OPENAI_API_KEY': 'sk-fixture-test-key'}):
                cmd = gui.build_command(
                    input_folder=tmp,
                    review='openai_compat',
                    review_config=str(EXAMPLE_CONFIG),
                    markdown_only=True,
                    global_toc=False,
                    punctuation_normalize=False,
                    screen_model='gpt-4o-mini',
                    screen_max_candidates=0,
                    screen_min_confidence='medium',
                )
            self.assertIn('--markdown-only', cmd)
            self.assertIn('--no-global-toc', cmd)
            self.assertIn('--no-punctuation-normalize', cmd)
            self.assertEqual(cmd[cmd.index('--screen-model') + 1], 'gpt-4o-mini')
            self.assertEqual(cmd[cmd.index('--screen-max-candidates') + 1], '0')
            self.assertEqual(cmd[cmd.index('--screen-min-confidence') + 1], 'medium')

    def test_gui_cloud_config_save_and_load_preserve_secret_and_respect_nous(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'review_config.local.json'
            empty = gui.load_local_cloud_defaults(cfg)
            self.assertFalse(empty['exists'])
            self.assertEqual(empty['default_mode'], 'ollama')

            with self.assertRaises(ValueError):
                gui.save_cloud_config('ftp://bad', 'sk-test-key-1234', 'gpt-4o', config_path=cfg)
            with self.assertRaises(ValueError):
                gui.save_cloud_config('https://api.openai.com/v1', '', 'gpt-4o', config_path=cfg)
            with self.assertRaises(ValueError):
                gui.save_cloud_config('https://api.openai.com/v1', 'sk-test-key-1234', '', config_path=cfg)

            msg = gui.save_cloud_config(
                'https://api.openai.com/v1/',
                'sk-test-key-1234',
                'gpt-4o',
                screen_enabled=True,
                screen_model='gpt-4o-mini',
                max_workers=4,
                screen_max_candidates='',
                screen_min_confidence='high',
                config_path=cfg,
            )
            self.assertIn('已保存', msg)
            saved = json.loads(cfg.read_text(encoding='utf-8'))
            self.assertEqual(saved['provider'], 'openai_compat')
            self.assertEqual(saved['openai_compat']['base_url'], 'https://api.openai.com/v1')
            self.assertEqual(saved['openai_compat']['api_key'], 'sk-test-key-1234')
            self.assertEqual(saved['text_screen']['model'], 'gpt-4o-mini')
            self.assertEqual(saved['text_screen']['max_candidates'], 200)

            # Re-saving with blank key preserves existing key; saved raw key is never returned in UI defaults.
            gui.save_cloud_config(
                'https://api.example.com/v1',
                '',
                'gpt-4o',
                screen_max_candidates='0',
                config_path=cfg,
            )
            loaded = gui.load_local_cloud_defaults(cfg)
            self.assertEqual(loaded['default_mode'], 'cloud')
            self.assertEqual(loaded['provider'], 'openai_compat')
            self.assertTrue(loaded['has_saved_key'])
            self.assertNotIn('sk-test-key-1234', json.dumps(loaded, ensure_ascii=False))
            self.assertEqual(loaded['screen_max_candidates'], '0')

            # Existing local nous config is recognized cleanly when .hermes exists, and respects nous saving.
            hermes_dir = Path(tmp) / '.hermes'
            hermes_dir.mkdir()
            nous_cfg = Path(tmp) / 'nous.json'
            gui.save_cloud_config(
                '',
                '',
                'openai/gpt-6.2-sol',
                screen_enabled=True,
                screen_model='openai/gpt-6-luna',
                max_workers=3,
                cloud_provider='nous',
                config_path=nous_cfg,
            )
            nous_defaults = gui.load_local_cloud_defaults(nous_cfg, hermes_home=hermes_dir)
            self.assertEqual(nous_defaults['default_mode'], 'cloud')
            self.assertEqual(nous_defaults['cloud_provider'], 'nous')
            self.assertTrue(nous_defaults['hermes_available'])
            self.assertEqual(nous_defaults['model'], 'openai/gpt-6.2-sol')
            self.assertEqual(nous_defaults['screen_model'], 'openai/gpt-6-luna')
            self.assertNotIn('nous', nous_defaults['status_markdown'].lower())

            # Public users without .hermes do not see Hermes channel switching or labels.
            public_defaults = gui.load_local_cloud_defaults(cfg, hermes_home=Path(tmp) / 'no-hermes')
            self.assertFalse(public_defaults['hermes_available'])
            self.assertEqual(public_defaults['cloud_provider'], 'openai_compat')
            self.assertNotIn('hermes', public_defaults['status_markdown'].lower())

    def test_gui_ui_pipeline_handles_blank_optional_fields_and_preserves_nous_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'book-parsed'
            folder.mkdir()
            pdf = root / 'book.pdf'
            pdf.write_bytes(b'%PDF-1.4\n')

            with patch.object(gui, 'run_pipeline', return_value=iter([('ok\n[exit] 0\n', None, None, None)])) as runner:
                states = list(gui.run_ui_pipeline(
                    None, str(pdf), '', '', 'offline', 'openai_compat',
                    '', '', '', True, '', 'qwen2.5vl:7b',
                    str(folder), '', False, True, True, 3, 3, 'high', '', '', '', '',
                    config_path=root / 'missing.json',
                ))
            self.assertTrue(states[-1][0].startswith('✅'))
            self.assertEqual(runner.call_args.args[5], 'offline')
            self.assertIsNone(runner.call_args.args[6])

            # Starting in cloud mode with nous selected initializes missing config without URL/API key.
            fresh_nous = root / 'fresh-nous.json'
            with patch.object(gui, 'run_pipeline', return_value=iter([('ok\n[exit] 0\n', None, None, None)])) as runner:
                list(gui.run_ui_pipeline(
                    None, str(pdf), '', '', 'cloud', 'nous',
                    '', '', 'openai/gpt-6.2-sol', True, 'openai/gpt-6-luna', 'qwen2.5vl:7b',
                    str(folder), '', False, True, True, 3, 3, 'high', '', '', '', '',
                    config_path=fresh_nous,
                ))
            self.assertTrue(fresh_nous.is_file())
            self.assertEqual(json.loads(fresh_nous.read_text(encoding='utf-8'))['provider'], 'nous')
            self.assertEqual(runner.call_args.args[5], 'nous')

            # Existing custom nous config is preserved untouched.
            nous_cfg = root / 'review_config.local.json'
            original = {
                'provider': 'nous',
                'global_toc': True,
                'external': {'enabled': True, 'model': 'openai/gpt-6.2-sol', 'max_workers': 3,
                             'max_calls': 80, 'output_token_budget': 200000, 'per_call_output_tokens': 2048},
                'text_screen': {'enabled': True, 'provider': 'nous', 'model': 'openai/gpt-6-luna'},
            }
            nous_cfg.write_text(json.dumps(original), encoding='utf-8')
            with patch.object(gui, 'run_pipeline', return_value=iter([('ok\n[exit] 0\n', None, None, None)])) as runner:
                list(gui.run_ui_pipeline(
                    None, str(pdf), '', '', 'cloud', 'nous',
                    '', '', 'openai/gpt-6.2-sol', True, 'openai/gpt-6-luna', 'qwen2.5vl:7b',
                    str(folder), '', False, True, True, 3, 3, 'high', '', '', '', '',
                    config_path=nous_cfg,
                ))
            self.assertEqual(runner.call_args.args[5], 'nous')
            self.assertEqual(runner.call_args.kwargs['review_config'], str(nous_cfg))
            self.assertEqual(json.loads(nous_cfg.read_text(encoding='utf-8')), original)

    def test_gui_summary_splits_ingest_and_review_elapsed_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / 'job.json'
            job.write_text(json.dumps({
                'status': 'complete',
                'elapsed_seconds': 412.4,
                'pending_review': [],
                'costs': {'ingest_elapsed_seconds': 313.5, 'model_calls': 244, 'known_tokens': 322407},
            }), encoding='utf-8')
            summary = gui._format_ui_summary('[exit] 0\n', None, None, str(job))
            self.assertIn('总耗时 412.4 秒（其中 PDF 解析 313.5 秒，整理与模型复核 98.9 秒）', summary)

    def test_gui_budget_placeholders_show_concrete_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(
                gui._budget_placeholders('offline'),
                ('离线模式无需设置', '离线模式无需设置', '离线模式无需设置'),
            )
            self.assertEqual(
                gui._budget_placeholders('ollama'),
                ('留空默认 64', '留空默认 131072', '留空默认 2048'),
            )
            missing = root / 'missing.json'
            self.assertEqual(
                gui._budget_placeholders('cloud', 'openai_compat', config_path=missing),
                ('留空默认 120', '留空默认 200000', '留空默认 2048'),
            )
            custom = root / 'custom.json'
            gui.save_cloud_config(
                'https://api.openai.com/v1', 'sk-test-1234', 'gpt-4o',
                max_calls=80, output_token_budget=245760, per_call_output_tokens=3072,
                config_path=custom,
            )
            self.assertEqual(
                gui._budget_placeholders('cloud', 'openai_compat', config_path=custom),
                ('留空默认 80', '留空默认 245760', '留空默认 3072'),
            )

    def test_cli_streams_stage_progress_to_stderr_keeping_stdout_pure_json(self):
        with tempfile.TemporaryDirectory(prefix='stage-progress-') as tmp:
            root = Path(tmp)
            folder, _ = fixture(root)
            outdir = root / 'out'
            completed = subprocess.run(
                [sys.executable, '-m', 'engine', '--input', str(folder), '--outdir', str(outdir),
                 '--review', 'offline', '--sample-pages', '0', '--markdown-only'],
                cwd=REPO,
                capture_output=True,
                encoding='utf-8',
                timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            summary = json.loads(completed.stdout.strip())
            self.assertEqual(summary['schema'], 'pdf_to_epub_result_v1')
            self.assertEqual(summary['version'], '0.6.7')
            self.assertNotIn('[stage]', completed.stdout)
            self.assertIn('[stage] 确定性版面整理', completed.stderr)
            self.assertIn('[stage] 正在导出 Markdown', completed.stderr)
            self.assertIn('[stage] 导出与校验完成', completed.stderr)

    def test_gui_summary_surfaces_latest_stage_while_running(self):
        running_log = '$ python -m engine\n[stage] 确定性版面整理（共 198 页）...\n[stage] 视觉版面复核进度：25/89（新增请求 25 次）\n'
        banner = gui._format_ui_summary(running_log, None, None, None)
        self.assertEqual(banner, '⏳ **正在处理中**：视觉版面复核进度：25/89（新增请求 25 次）')

    def test_text_screen_and_verify_invoke_progress_callbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, _ = fixture(root)
            doc = {'page_count': 1, 'pdf': str(folder / 'book.pdf')}
            prepared = {
                'blocks': [
                    {'source_id': 's1', 'page': 0, 'order': 0, 'role': 'heading', 'text': '第一章', 'bbox': [0.1, 0.1, 0.4, 0.15]},
                    {'source_id': 's2', 'page': 0, 'order': 1, 'role': 'body', 'text': '这是一段出现错别字测试的完整句子，后面还有足够多的文字用于上下文锚定定位。', 'bbox': [0.1, 0.2, 0.9, 0.35]},
                ]
            }
            screen_events, verify_events = [], []
            screen_res = screen_book_text(
                doc, prepared,
                lambda prompt, **kw: '{"findings":[{"id":0,"quote":"错别字测试","category":"typo","reason":"错字","confidence":"high"}]}',
                max_workers=1,
                progress=lambda kind, done, total: screen_events.append((kind, done, total)),
            )
            self.assertEqual(screen_events, [('start', 0, 1), ('chunk', 1, 1)])
            self.assertEqual(len(screen_res['findings']), 1)

            def fake_vision(prompt, images, **kw):
                return '{"action":"keep","old":"","new":"","reason":"原图无误"}'

            # Bypass PDF rasterization cleanly by letting fixture PDF have 1 page or verify start event runs on empty/invalid PDF safely
            import pymupdf
            pdf_path = root / 'sample.pdf'
            d = pymupdf.open()
            page = d.new_page()
            page.insert_text((72, 144), 'test line')
            d.save(str(pdf_path))
            d.close()
            doc['pdf'] = str(pdf_path)

            verify_screen_findings(
                doc, prepared, screen_res['findings'], fake_vision,
                max_workers=1, confirm_edits=False,
                progress=lambda kind, done, total: verify_events.append((kind, done, total)),
            )
            self.assertEqual(verify_events, [('start', 0, 1), ('crop', 1, 1)])


if __name__ == '__main__':
    unittest.main()
