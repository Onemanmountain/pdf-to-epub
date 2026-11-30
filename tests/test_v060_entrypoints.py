"""Daily entrypoints use actual v060 receipts without OCR or paid requests."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import gui
from engine import __main__ as unified
from engine.v060 import __main__ as cli
from engine.v060.local import PASSES
from tests.test_v060_runner import fixture
from tests.test_v061_entrypoints import configuration


REPO = Path(__file__).resolve().parents[1]
SHELL = shutil.which('pwsh') or shutil.which('powershell')


def report():
    return dict(status='complete_with_review_pending', elapsed_seconds=.1, package_verified=True,
                outputs={}, pending_review=[{'task_id': 'retained'}],
                execution_origin='runtime_model', runtime_evidence_summary={'layout_breaks': 2, 'added_sources': 1},
                costs={'new_project_api_calls': 0, 'project_api_calls': 2})


class DailyEntryPointTests(unittest.TestCase):
    def test_default_contract_passes_title_and_sibling_output_without_ingest(self):
        with tempfile.TemporaryDirectory(prefix='daily entry ') as tmp:
            folder = Path(tmp) / 'parsed book'
            folder.mkdir()
            with patch.object(cli, 'run', return_value=report()) as run, patch.object(cli, 'ingest') as ingest, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(['--input', str(folder), '--review', 'offline']), 0)
            self.assertEqual(run.call_args.kwargs['passes'], ','.join(PASSES))
            self.assertEqual(Path(run.call_args.kwargs['contract']), cli.RUNTIME_CONTRACT)
            self.assertEqual(run.call_args.kwargs['title'], 'parsed book')
            self.assertEqual(Path(run.call_args.args[1]), Path(tmp) / 'parsed book-v060')
            self.assertIsNone(run.call_args.kwargs['callback'])
            self.assertFalse(run.call_args.kwargs['resume_implementation_update'])
            ingest.assert_not_called()
            summary = json.loads(output.getvalue())
            self.assertEqual(summary['pending_review_count'], 1)
            self.assertEqual(summary['costs']['new_project_api_calls'], 0)
            self.assertEqual(summary['execution_origin'], 'runtime_model')
            self.assertEqual(Path(summary['job']), Path(tmp) / 'parsed book-v060/job.json')

    def test_unified_default_and_explicit_v050_fallback(self):
        with patch('engine.v060.__main__.main', return_value=7) as launch:
            self.assertEqual(unified.main(['--input', 'cached']), 7)
            launch.assert_called_once_with(['--input', 'cached'])
        with patch('engine.v050.__main__.main', return_value=8) as legacy:
            self.assertEqual(unified.main(['--engine', 'v050', '--input', 'cached']), 8)
            legacy.assert_called_once_with(['--input', 'cached'])

    def test_invalid_budget_or_overlapping_output_never_ingests_or_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'input'
            folder.mkdir()
            cases = [ ['--pdf', 'unopened.pdf', '--review', 'nous'],
                      ['--pdf', 'unopened.pdf', '--max-calls', '-1'],
                      ['--input', str(folder), '--outdir', str(folder / 'output')] ]
            for args in cases:
                with self.subTest(args=args), patch.object(cli, 'ingest') as ingest, \
                        patch.object(cli, 'run') as run, contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        cli.main(args)
                    ingest.assert_not_called()
                    run.assert_not_called()

    def test_budgeted_nous_transport_and_scopes_reach_runtime_without_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / 'original input.pdf'
            pdf.write_bytes(b'not-parsed-or-rendered-in-mocked-run')
            config = Path(tmp) / 'review-config.json'
            configuration(config, provider='nous', enabled=True)
            with patch.object(cli, 'OpenAICompatClient', autospec=True) as client, \
                    patch.object(cli, 'CloudReviewAdapter', autospec=True) as adapter, \
                    patch.object(cli, 'run', return_value=report()) as run, contextlib.redirect_stdout(io.StringIO()):
                cli.main(['--input', tmp, '--pdf', str(pdf), '--outdir', str(Path(tmp).with_name(Path(tmp).name + '-result')),
                          '--review', 'nous', '--review-config', str(config), '--max-calls', '2', '--output-token-budget', '4096',
                          '--input-token-estimate-budget', '9000', '--per-call-output-tokens', '1024',
                          '--model', 'test/model', '--review-page', '2', '--review-boundary', '3',
                          '--resume-implementation-update'])
            args = run.call_args.kwargs
            self.assertIs(args['callback'], adapter.return_value)
            self.assertEqual((args['max_calls'], args['max_output_tokens'], args['max_input_tokens'],
                              args['per_call_output_tokens']), (2, 4096, 9000, 1024))
            self.assertEqual((args['review_pages'], args['review_boundaries']), ([1], [2]))
            self.assertEqual(args['model'], 'test/model')
            self.assertTrue(args['resume_implementation_update'])
            self.assertIs(args['transport_identity'], adapter.return_value.transport_identity.return_value)
            self.assertEqual(client.call_args.kwargs['provider'], 'nous')
            self.assertEqual(client.call_args.kwargs['model'], 'test/model')
            self.assertIsNone(args['toc_callback'])
            client.return_value.chat_text.assert_not_called()
            adapter.return_value.assert_not_called()
            self.assertEqual(args['pdf'], str(pdf))

    def test_implementation_resume_pdf_only_rejected_before_ingest_or_client(self):
        client = Mock()
        module = types.SimpleNamespace(NousVisionClient=client)
        with patch.dict(sys.modules, {'engine.nous_vision': module}), patch.object(cli, 'ingest') as ingest, \
                patch.object(cli, 'run') as run, contextlib.redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit) as caught:
                cli.main(['--pdf', 'must-not-open.pdf', '--review', 'nous', '--max-calls', '2',
                          '--output-token-budget', '4096', '--resume-implementation-update'])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn('requires existing --input', error.getvalue())
        ingest.assert_not_called()
        client.assert_not_called()
        run.assert_not_called()

    def test_gui_consumes_json_actual_attempt_paths_and_reports_pending_and_calls(self):
        with tempfile.TemporaryDirectory(prefix='gui outputs ') as tmp:
            root = Path(tmp)
            folder = root / 'input book'
            folder.mkdir()
            artifacts = root / 'result/attempts/000002-artifacts/output'
            artifacts.mkdir(parents=True)
            md, epub, job = artifacts / 'book.md', artifacts / 'book.epub', root / 'result/job.json'
            for file in (md, epub, job):
                file.write_text('stub', encoding='utf-8')
            expected = report()
            expected['outputs'] = dict(markdown=str(md), epub=str(epub))
            summary = cli.result_summary(expected, root / 'result')
            proc = types.SimpleNamespace(stdout=iter(['progress\n', json.dumps(summary) + '\n']), returncode=0,
                                         wait=lambda: 0)
            with patch.object(gui.subprocess, 'Popen') as launch:
                launch.return_value.__enter__.return_value = proc
                result = list(gui.run_pipeline(str(folder), '', '', '', '', 'offline', 0, 0, None, 3))[-1]
            self.assertEqual(result[1:], (str(md), str(epub), str(job)))
            self.assertIn('status=complete_with_review_pending; pending=1; new_api_calls=0; recorded_api_calls=2', result[0])
            self.assertIn('处理来源=程序模型; 运行时段界=2; 运行时补入来源=1', result[0])
            command = launch.call_args.args[0]
            self.assertEqual(command[1:5], ['-m', 'engine', '--engine', 'v060'])

    def test_gui_explicit_fallback_and_nous_model_and_per_call_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy = gui.build_command(input_folder=tmp, engine='v050', review='offline')
            self.assertEqual(legacy[legacy.index('--engine') + 1], 'v050')
            self.assertTrue(legacy[legacy.index('--outdir') + 1].endswith('-v050'))
            config = Path(tmp) / 'review-config.json'
            configuration(config, provider='nous', enabled=True)
            command = gui.build_command(input_folder=tmp, review='nous', max_calls=2, output_token_budget=4096,
                                        model='test/model', per_call_output_tokens=1024, review_config=str(config))
            self.assertEqual(command[command.index('--model') + 1], 'test/model')
            self.assertEqual(command[command.index('--per-call-output-tokens') + 1], '1024')

    def test_gui_failure_does_not_present_old_complete_receipt_as_current_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'input'
            folder.mkdir()
            output = Path(tmp) / 'output'
            output.mkdir()
            (output / 'job.json').write_text(json.dumps(report()), encoding='utf-8')
            proc = types.SimpleNamespace(stdout=iter(['failed attempt\n']), returncode=1, wait=lambda: 1)
            with patch.object(gui.subprocess, 'Popen') as launch:
                launch.return_value.__enter__.return_value = proc
                result = list(gui.run_pipeline(str(folder), '', '', '', str(output), 'offline', 0, 0, None, 0))[-1]
            self.assertIn('[result] status=failed', result[0])
            self.assertNotIn('[result] status=complete', result[0])
            self.assertEqual(result[1:3], (None, None))

    def test_real_gui_process_receives_actual_epub_markdown_and_receipt(self):
        with tempfile.TemporaryDirectory(prefix='real GUI ') as tmp:
            folder, _ = fixture(Path(tmp))
            result = list(gui.run_pipeline(str(folder), '', '', '', '', 'offline', 0, 0, None, 0))[-1]
            self.assertIn('[exit] 0', result[0])
            self.assertIn('new_model_calls=0; model_calls=0; local_model_calls=0; external_api_calls=0', result[0])
            for path in result[1:]:
                self.assertIsNotNone(path)
                self.assertTrue(Path(path).is_file())
            self.assertIn('attempts', result[2])
            self.assertEqual(json.loads(Path(result[3]).read_text(encoding='utf-8'))['costs']['new_ocr_calls'], 0)

    def test_real_unified_cli_reuses_cached_input_without_contract_or_title(self):
        with tempfile.TemporaryDirectory(prefix='real CLI ') as tmp:
            root = Path(tmp)
            folder, _ = fixture(root)
            destination = root / 'actual output'
            completed = subprocess.run([sys.executable, '-m', 'engine', '--input', str(folder),
                                        '--outdir', str(destination), '--sample-pages', '0', '--markdown-only', '--review', 'offline'],
                                       cwd=REPO, capture_output=True, encoding='utf-8', timeout=60)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            summary = json.loads(completed.stdout.splitlines()[-1])
            self.assertTrue(Path(summary['outputs']['markdown']).is_file())
            receipt = json.loads(Path(summary['job']).read_text(encoding='utf-8'))
            self.assertEqual(receipt['costs']['new_project_api_calls'], 0)
            self.assertEqual(receipt['costs']['new_ocr_calls'], 0)
            self.assertEqual(receipt['identity']['configuration']['passes'], list(PASSES))

    @unittest.skipUnless(SHELL, 'PowerShell unavailable')
    def test_real_powershell_invokes_daily_cli_with_spaced_cached_paths(self):
        with tempfile.TemporaryDirectory(prefix='real PS ') as tmp:
            root = Path(tmp)
            folder, _ = fixture(root)
            output = root / 'PS output'
            completed = subprocess.run([SHELL, '-NoProfile', '-File', str(REPO / 'scripts/pdf-to-epub.ps1'),
                                        '-InputFolder', str(folder), '-OutDir', str(output), '-Title', 'Two Words',
                                        '-SamplePages', '0', '-MarkdownOnly', '-Review', 'offline', '-Python', sys.executable],
                                       cwd=REPO, capture_output=True, encoding='utf-8', errors='replace', timeout=60)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            summaries = [json.loads(line) for line in completed.stdout.splitlines() if line.startswith('{')]
            self.assertEqual(summaries[-1]['engine'], 'v060')
            self.assertTrue(Path(summaries[-1]['outputs']['markdown']).is_file())
            self.assertEqual(summaries[-1]['costs']['new_ocr_calls'], 0)

    @unittest.skipUnless(SHELL, 'PowerShell unavailable')
    def test_powershell_explicit_fallback_and_nous_flags(self):
        with tempfile.TemporaryDirectory(prefix='PS args ') as tmp:
            config = Path(tmp) / 'review-config.json'
            configuration(config, provider='nous', enabled=True)
            completed = subprocess.run([SHELL, '-NoProfile', '-File', str(REPO / 'scripts/pdf-to-epub.ps1'),
                                        '-InputFolder', tmp, '-EngineVersion', 'v060', '-Review', 'nous', '-ReviewConfig', str(config),
                                        '-MaxCalls', '2', '-OutputTokenBudget', '4096', '-PerCallOutputTokens', '1024',
                                        '-Model', 'test/model', '-DryRun'], capture_output=True,
                                       encoding='utf-8', errors='replace', timeout=30)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            args = json.loads(completed.stdout.lstrip('\ufeff'))['arguments']
            self.assertEqual(args[:4], ['-m', 'engine', '--engine', 'v060'])
            self.assertEqual(args[args.index('--model') + 1], 'test/model')
            self.assertEqual(args[args.index('--per-call-output-tokens') + 1], '1024')

    @unittest.skipUnless(SHELL, 'PowerShell unavailable')
    def test_powershell_preserves_failed_engine_exit_code(self):
        with tempfile.TemporaryDirectory(prefix='PS failure ') as tmp:
            folder = Path(tmp) / 'incomplete cached input'
            folder.mkdir()
            completed = subprocess.run([SHELL, '-NoProfile', '-File', str(REPO / 'scripts/pdf-to-epub.ps1'),
                                        '-InputFolder', str(folder), '-OutDir', str(Path(tmp) / 'output'),
                                        '-Review', 'offline', '-Python', sys.executable], capture_output=True,
                                       encoding='utf-8', errors='replace', timeout=60)
            self.assertEqual(completed.returncode, 1)
            self.assertNotIn('[done] 输出目录', completed.stdout)


if __name__ == '__main__':
    unittest.main()
