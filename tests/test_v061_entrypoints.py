"""v0.6.1 selects local review and requires file approval for external service."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import gui
from engine.v060 import __main__ as cli
from engine.v060.review_config import DEFAULT_CONFIG, resolve_review


REPO = Path(__file__).resolve().parents[1]
SHELL = shutil.which('pwsh') or shutil.which('powershell')


def configuration(path, *, provider='ollama', enabled=False, max_calls=2, output_token_budget=4096):
    value = json.loads(DEFAULT_CONFIG.read_text(encoding='utf-8'))
    value['provider'] = provider
    value['external'].update(enabled=enabled, max_calls=max_calls, output_token_budget=output_token_budget)
    path.write_text(json.dumps(value), encoding='utf-8')
    return value


def report():
    return dict(status='complete_with_review_pending', outputs={}, pending_review=[{}], costs={})


class ReviewConfigurationTests(unittest.TestCase):
    def test_default_is_local_qwen_and_external_budgets_are_zero(self):
        value = resolve_review()
        self.assertEqual((value['provider'], value['model'], value['num_ctx']), ('ollama', 'qwen2.5vl:7b', 16384))
        source = json.loads(DEFAULT_CONFIG.read_text(encoding='utf-8'))
        self.assertIs(source['external']['enabled'], False)
        self.assertEqual((source['external']['max_calls'], source['external']['output_token_budget']), (0, 0))

    def test_cli_cannot_enable_external_or_supply_missing_file_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            for provider, enabled in [('ollama', False), ('ollama', True), ('nous', False)]:
                configuration(path, provider=provider, enabled=enabled)
                with self.subTest(provider=provider, enabled=enabled), self.assertRaises(ValueError):
                    resolve_review(path, review='nous', max_calls=3, output_token_budget=6000)
            value = configuration(path, provider='nous', enabled=True)
            value['external']['max_calls'] = 0
            path.write_text(json.dumps(value), encoding='utf-8')
            with self.assertRaises(ValueError):
                resolve_review(path, review='nous', max_calls=3, output_token_budget=6000)

    def test_manual_file_enablement_selects_external_and_uses_its_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            configuration(path, provider='nous', enabled=True)
            value = resolve_review(path)
            self.assertEqual((value['provider'], value['model'], value['max_calls'], value['output_token_budget']),
                             ('nous', 'openai/gpt-6.1-sol', 2, 4096))

    def test_external_cli_may_narrow_but_cannot_increase_file_ceilings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            configuration(path, provider='nous', enabled=True)
            for kwargs in ({'max_calls': 3}, {'output_token_budget': 4097}, {'per_call_output_tokens': 2049}):
                with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, 'exceeds the external budget'):
                    resolve_review(path, **kwargs)
            value = resolve_review(path, max_calls=1, output_token_budget=2048, per_call_output_tokens=1024)
            self.assertEqual((value['max_calls'], value['output_token_budget'], value['per_call_output_tokens']),
                             (1, 2048, 1024))

    def test_offline_survives_missing_config_and_invalid_budget_types_fail(self):
        self.assertEqual(resolve_review('missing-config.json', review='offline')['provider'], 'offline')
        for kwargs in ({'max_calls': True}, {'output_token_budget': -1}, {'per_call_output_tokens': 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                resolve_review(**kwargs)


class LocalEntryPointTests(unittest.TestCase):
    def test_default_constructs_local_adapter_and_forwards_preflight_identity(self):
        adapter = Mock()
        from engine.v060.ollama_review import ADAPTER
        identity = dict(adapter=ADAPTER, model_digest='mock-local-model')
        adapter.preflight.return_value = identity
        with tempfile.TemporaryDirectory() as tmp, \
                patch('engine.v060.ollama_review.OllamaAdapter', return_value=adapter) as constructor, \
                patch.dict(sys.modules, {'engine.nous_vision': None}), \
                patch.object(cli, 'ingest') as ingest, patch.object(cli, 'run', return_value=report()) as run, \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            cli.main(['--input', tmp])
        constructor.assert_called_once_with('http://127.0.0.1:11434', 'qwen2.5vl:7b', num_ctx=16384,
                                            timeout=600, keep_alive='5m')
        adapter.preflight.assert_called_once_with()
        self.assertIs(run.call_args.kwargs['callback'], adapter)
        self.assertEqual(run.call_args.kwargs['transport_identity'], identity)
        self.assertEqual(run.call_args.kwargs['max_calls'], 64)
        self.assertEqual(run.call_args.kwargs['max_output_tokens'], 131072)
        self.assertEqual(json.loads(stdout.getvalue())['version'], cli.__version__)
        ingest.assert_not_called()

    def test_service_absence_fails_before_ocr_or_runner_without_fallback(self):
        adapter = Mock()
        adapter.preflight.side_effect = RuntimeError('Start Ollama and install qwen2.5vl:7b')
        with patch('engine.v060.ollama_review.OllamaAdapter', return_value=adapter), \
                patch.object(cli, 'ingest') as ingest, patch.object(cli, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'Start Ollama'):
                cli.main(['--pdf', 'must-not-open.pdf'])
        ingest.assert_not_called()
        run.assert_not_called()

    def test_offline_constructs_neither_adapter(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {'engine.nous_vision': None}), \
                patch('engine.v060.ollama_review.OllamaAdapter') as constructor, \
                patch.object(cli, 'run', return_value=report()) as run, contextlib.redirect_stdout(io.StringIO()):
            cli.main(['--input', tmp, '--review', 'offline'])
        constructor.assert_not_called()
        self.assertIsNone(run.call_args.kwargs['callback'])
        self.assertEqual(run.call_args.kwargs['max_calls'], 0)

    def test_external_cli_flag_cannot_bypass_default_file_gate(self):
        with patch.dict(sys.modules, {'engine.nous_vision': None}), patch.object(cli, 'ingest') as ingest, \
                patch.object(cli, 'run') as run, contextlib.redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit):
                cli.main(['--pdf', 'must-not-open.pdf', '--review', 'nous', '--max-calls', '4',
                          '--output-token-budget', '8192'])
        self.assertIn('manually set provider=nous', stderr.getvalue())
        ingest.assert_not_called()
        run.assert_not_called()

    def test_manual_external_config_reaches_nous_without_contact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / 'config.json'
            configuration(config, provider='nous', enabled=True)
            with patch.object(cli, 'OpenAICompatClient', autospec=True) as client, \
                    patch.object(cli, 'CloudReviewAdapter', autospec=True) as adapter, \
                    patch.object(cli, 'run', return_value=report()) as run, contextlib.redirect_stdout(io.StringIO()):
                cli.main(['--input', tmp, '--review-config', str(config)])
            self.assertIs(run.call_args.kwargs['callback'], adapter.return_value)
            self.assertEqual(run.call_args.kwargs['max_calls'], 2)
            self.assertEqual(client.call_args.kwargs['provider'], 'nous')
            self.assertIs(run.call_args.kwargs['toc_callback'], client.return_value.chat_text)
            client.return_value.chat_text.assert_not_called()
            adapter.return_value.assert_not_called()

    def test_implementation_replay_uses_saved_identity_without_service_contact(self):
        settings = resolve_review()
        transport = {name: settings[name] for name in ('endpoint', 'model', 'num_ctx', 'timeout', 'keep_alive', 'image_max_edge')}
        from engine.v060.local_images import POLICY
        transport['image_policy'] = POLICY
        from engine.v060.ollama_review import ADAPTER
        transport.update(adapter=ADAPTER, model_digest='saved-model')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, output = root / 'input', root / 'output'
            folder.mkdir()
            output.mkdir()
            (output / 'job.json').write_text(json.dumps({'identity': {'configuration': {'transport_identity': transport}}}), encoding='utf-8')
            with patch('engine.v060.ollama_review.OllamaAdapter') as constructor, \
                    patch.object(cli, 'run', return_value=report()) as run, contextlib.redirect_stdout(io.StringIO()):
                cli.main(['--input', str(folder), '--outdir', str(output), '--resume-implementation-update'])
            constructor.return_value.preflight.assert_not_called()
            self.assertEqual(run.call_args.kwargs['transport_identity'], transport)
            self.assertTrue(run.call_args.kwargs['resume_implementation_update'])
            transport['model'] = 'different:7b'
            (output / 'job.json').write_text(json.dumps({'identity': {'configuration': {'transport_identity': transport}}}), encoding='utf-8')
            with patch('engine.v060.ollama_review.OllamaAdapter') as constructor, \
                    patch.object(cli, 'run') as run, contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(['--input', str(folder), '--outdir', str(output), '--resume-implementation-update'])
            constructor.return_value.preflight.assert_not_called()
            run.assert_not_called()

    def test_gui_default_and_external_gate_match_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = gui.build_command(input_folder=tmp)
            self.assertEqual(command[0], sys.executable)
            self.assertEqual(command[command.index('--review') + 1], 'ollama')
            self.assertEqual(command[command.index('--model') + 1], 'qwen2.5vl:7b')
            with self.assertRaises(ValueError):
                gui.build_command(input_folder=tmp, review='nous', max_calls=4, output_token_budget=8192)

    def test_gui_reports_local_model_calls_separately_from_external_api_calls(self):
        value = report()
        value['costs'] = dict(new_model_calls=3, model_calls=3, local_model_calls=3, external_api_calls=0,
                             new_project_api_calls=3, project_api_calls=3)
        summary = cli.result_summary(value, REPO / 'unused-mocked-output')
        process = types.SimpleNamespace(stdout=iter([json.dumps(summary) + '\n']), returncode=0, wait=lambda: 0)
        with tempfile.TemporaryDirectory() as tmp, patch.object(gui.subprocess, 'Popen') as launch:
            launch.return_value.__enter__.return_value = process
            result = list(gui.run_pipeline(tmp, '', '', '', '', 'offline', 0, 0, None, 0))[-1]
        self.assertIn('local_model_calls=3; external_api_calls=0', result[0])
        self.assertNotIn('new_api_calls=3', result[0])

    @unittest.skipUnless(SHELL, 'PowerShell unavailable')
    def test_powershell_default_defers_to_config_and_external_flag_is_gated(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = [SHELL, '-NoProfile', '-File', str(REPO / 'scripts/pdf-to-epub.ps1'),
                       '-InputFolder', tmp, '-DryRun']
            result = subprocess.run(command, capture_output=True, encoding='utf-8', errors='replace', timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads(result.stdout.lstrip('\ufeff'))['arguments']
            self.assertNotIn('--review', args)
            result = subprocess.run(command + ['-Review', 'nous', '-MaxCalls', '4', '-OutputTokenBudget', '8192'],
                                    capture_output=True, encoding='utf-8', errors='replace', timeout=30)
            self.assertNotEqual(result.returncode, 0)


if __name__ == '__main__':
    unittest.main()
