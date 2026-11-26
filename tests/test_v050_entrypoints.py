"""User entry points must preserve explicit spending intent and safe paths."""
import contextlib
import io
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
from engine.v050 import __main__ as cli
from tests.test_v061_entrypoints import configuration


REPO = Path(__file__).resolve().parents[1]
SHELL = shutil.which('pwsh') or shutil.which('powershell')


class EntryPointTests(unittest.TestCase):
    def test_gui_defaults_to_offline_without_any_inference_import(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {'engine.nous_vision': None}):
            folder = Path(tmp) / 'parsed book'
            folder.mkdir()
            command = gui.build_command(input_folder=str(folder), title='My Book', review='offline')
            self.assertEqual(command[1:5], ['-m', 'engine', '--engine', 'v060'])
            self.assertEqual(command[command.index('--review') + 1], 'offline')
            self.assertNotIn('--max-calls', command)
            self.assertEqual(command[command.index('--title') + 1], 'My Book')
            self.assertFalse((Path(tmp) / 'parsed book-v060').exists())

    def test_pdf_inside_parser_input_does_not_put_default_output_inside_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'parsed'
            folder.mkdir()
            pdf = folder / 'book.pdf'
            pdf.write_bytes(b'not-read-by-launcher')
            command = gui.build_command(input_folder=str(folder), pdf=str(pdf))
            output = Path(command[command.index('--outdir') + 1])
            self.assertEqual(output, Path(tmp) / 'parsed-v060')
            with self.assertRaises(ValueError):
                gui.build_command(input_folder=str(folder), outdir=str(folder / 'output'))

    def test_gui_external_review_requires_both_positive_integer_budgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'review-config.json'
            configuration(config, provider='nous', enabled=True, max_calls=4, output_token_budget=8192)
            for calls, tokens in [(0, 8192), (4, 0), (-1, 8192), (1.5, 8192), (True, 8192)]:
                with self.subTest(calls=calls, tokens=tokens), self.assertRaises(ValueError):
                    gui.build_command(input_folder=tmp, review='nous', max_calls=calls, output_token_budget=tokens, review_config=str(config))
            command = gui.build_command(input_folder=tmp, review='nous', max_calls=4,
                                        output_token_budget=8192, input_token_estimate_budget=40000, review_config=str(config))
            for key, value in [('--max-calls', '4'), ('--output-token-budget', '8192'),
                               ('--input-token-estimate-budget', '40000')]:
                self.assertEqual(command[command.index(key) + 1], value)

    def test_invalid_gui_request_never_spawns_a_process(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(gui.subprocess, 'Popen') as launch:
            result = list(gui.run_pipeline(tmp, '', 'Book', '', '', 'nous', 0, 0, None, 3))
            self.assertEqual(len(result), 1)
            self.assertTrue(result[0][0].startswith('[X]'))
            launch.assert_not_called()

    def test_cli_offline_calls_runner_without_a_client_or_new_parser(self):
        expected = dict(status='complete_with_review_pending', elapsed_seconds=0,
                        package_verified=False, outputs=dict(markdown='book.md'), pending_review=[{}])
        with patch.dict(sys.modules, {'engine.nous_vision': None}), patch.object(cli, 'run', return_value=expected) as run, \
                patch.object(cli, 'ingest') as ingest, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(['--input', 'parsed', '--outdir', 'result', '--title', 'Book', '--markdown-only']), 0)
        self.assertIsNone(run.call_args.kwargs['callback'])
        self.assertEqual(run.call_args.kwargs['model'], 'offline')
        self.assertEqual(run.call_args.kwargs['max_calls'], 0)
        self.assertIn('complete_with_review_pending', output.getvalue())
        ingest.assert_not_called()

    def test_cli_rejects_unbudgeted_external_review_before_constructing_client(self):
        with patch.dict(sys.modules, {'engine.nous_vision': None}), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                cli.main(['--input', 'parsed', '--outdir', 'result', '--title', 'Book', '--review', 'nous'])
            self.assertEqual(caught.exception.code, 2)

    def test_cli_explicit_review_scopes_convert_physical_pages_without_enabling_model(self):
        expected = dict(status='complete', elapsed_seconds=0, package_verified=False,
                        outputs=dict(markdown='book.md'))
        with patch.object(cli, 'run', return_value=expected) as run, \
                patch.object(cli, 'ingest') as ingest, contextlib.redirect_stdout(io.StringIO()):
            result = cli.main(['--input', 'parsed', '--outdir', 'result', '--title', 'Book',
                               '--review-page', '2', '--review-page', '5', '--review-boundary', '7'])
        self.assertEqual(result, 0)
        self.assertEqual(run.call_args.kwargs['review_pages'], [1, 4])
        self.assertEqual(run.call_args.kwargs['review_boundaries'], [6])
        self.assertIsNone(run.call_args.kwargs['callback'])
        self.assertEqual(run.call_args.kwargs['max_calls'], 0)
        ingest.assert_not_called()

    def test_cli_invalid_review_page_rejected_before_starting_parser(self):
        with patch.object(cli, 'ingest') as ingest, patch.object(cli, 'run') as run, \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(['--pdf', 'original.pdf', '--outdir', 'result', '--title', 'Book',
                          '--review-boundary', '0'])
        ingest.assert_not_called()
        run.assert_not_called()

    @unittest.skipUnless(SHELL, 'PowerShell unavailable')
    def test_powershell_dry_run_keeps_paths_and_default_offline_without_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'parsed book'
            folder.mkdir()
            pdf = folder / 'original.pdf'
            pdf.write_bytes(b'not-read-in-dry-run')
            result = subprocess.run([SHELL, '-NoProfile', '-File', str(REPO / 'scripts/pdf-to-epub.ps1'),
                                     '-InputFolder', str(folder), '-Pdf', str(pdf), '-Title', 'Two Words',
                                     '-ReviewPage', '2', '-ReviewBoundary', '7', '-Review', 'offline', '-DryRun'],
                                    capture_output=True, encoding='utf-8', errors='replace', timeout=30,
                                    env={k: v for k, v in os.environ.items() if k != 'PDF2EPUB_ENGINE'})
            self.assertEqual(result.returncode, 0, result.stderr)
            command = json.loads(result.stdout.lstrip('\ufeff'))['arguments']
            self.assertEqual(command[:4], ['-m', 'engine', '--engine', 'v060'])
            self.assertEqual(command[command.index('--title') + 1], 'Two Words')
            self.assertEqual(command[command.index('--review') + 1], 'offline')
            self.assertEqual(command[command.index('--review-page') + 1], '2')
            self.assertEqual(command[command.index('--review-boundary') + 1], '7')
            self.assertEqual(Path(command[command.index('--outdir') + 1]), Path(tmp) / 'parsed book-v060')
            self.assertNotIn('--author', command)  # Empty native PowerShell arguments are lossy on Windows 5.
            self.assertFalse((Path(tmp) / 'parsed book-v060').exists())

    @unittest.skipUnless(SHELL, 'PowerShell unavailable')
    def test_powershell_rejects_unbudgeted_external_review_even_for_dry_run(self):
        result = subprocess.run([SHELL, '-NoProfile', '-File', str(REPO / 'scripts/pdf-to-epub.ps1'),
                                 '-InputFolder', str(REPO), '-Review', 'nous', '-DryRun'],
                                capture_output=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('engine.v050', result.stdout)


if __name__ == '__main__':
    unittest.main()
