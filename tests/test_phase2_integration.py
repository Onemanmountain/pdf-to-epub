"""Exercise the Phase 2 entry point and writeback without contacting a model."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch


from engine import nous_bridge
from engine.v050.document import digest, save_json
from engine.v060 import runner
from engine.v060.__main__ import main
from engine.v060.text_screen import verify_screen_findings
from tests.test_v060_layout import fixture


class Phase2IntegrationTests(unittest.TestCase):
    def test_entrypoint_uses_one_pool_for_same_provider_and_closes_on_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'review.json'
            save_json(config, dict(provider='nous', external=dict(enabled=True, model='vision',
                text_model='toc', max_calls=3, output_token_budget=1024, per_call_output_tokens=256)))
            argv = ['--input', str(root/'input'), '--review-config', str(config), '--text-screen',
                    '--screen-model', 'lead', '--screen-max-candidates', '0',
                    '--screen-min-confidence', 'medium', '--max-workers', '4']
            with patch('engine.v060.__main__.OpenAICompatClient') as create, \
                    patch('engine.v060.__main__.run', side_effect=RuntimeError('conversion failed')) as run:
                with self.assertRaisesRegex(RuntimeError, 'conversion failed'):
                    main(argv)
                args = run.call_args.kwargs
                self.assertEqual(args['max_workers'], 4)
                self.assertIsNone(args['screen_config']['max_candidates'])
                self.assertEqual(args['screen_config']['min_confidence'], 'medium')
                self.assertEqual(create.call_args.kwargs['max_workers'], 4)
                create.assert_called_once()
                client = create.return_value
                args['screen_callback']('probe', max_output_tokens=17)
                client.chat_text.assert_called_once_with('probe', max_output_tokens=17, model='lead', reasoning_effort='none')
                self.assertIs(args['screen_vision_callback'].client, client)
                self.assertFalse(args['screen_vision_callback'].use_compact_protocol)
                self.assertIs(args['toc_callback'], client.chat_text)
                client.close.assert_called_once()

    def test_mixed_text_model_uses_low_reasoning_for_toc_when_visual_effort_is_none(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'review.json'
            save_json(config, dict(provider='nous', external=dict(
                enabled=True, model='openai/gpt-6-luna', text_model='openai/gpt-6.2-sol',
                reasoning_effort='none', max_calls=3, output_token_budget=1024, per_call_output_tokens=256)))
            with patch('engine.v060.__main__.OpenAICompatClient') as create, \
                    patch('engine.v060.__main__.run', return_value={'status': 'complete'}) as run, \
                    patch('builtins.print'):
                main(['--input', str(root / 'input'), '--review-config', str(config)])
                client = create.return_value
                args = run.call_args.kwargs
                args['toc_callback']('toc prompt', max_output_tokens=64)
                client.chat_text.assert_called_once_with('toc prompt', max_output_tokens=64, reasoning_effort='low')
                client.close.assert_called_once()

    def test_distinct_backend_and_credential_redaction_and_opt_out(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root/'review.json'
            save_json(config, dict(provider='nous', external=dict(enabled=True, model='vision',
                max_calls=3, output_token_budget=1024, per_call_output_tokens=256),
                openai_compat=dict(enabled=True, base_url='https://example.invalid/v1', api_key='fixture-only'),
                text_screen=dict(enabled=True, provider='openai_compat', model='text', max_workers=2)))
            argv = ['--input', str(root/'input'), '--review-config', str(config)]
            for flags in ([], ['--no-text-screen'], ['--resume-implementation-update'], ['--screen-provider', 'ollama']):
                with self.subTest(flags=flags), patch('engine.v060.__main__.OpenAICompatClient') as create, \
                        patch('engine.v060.__main__.OllamaTextClient') as ollama, \
                        patch('engine.v060.__main__.run', return_value={'status':'complete'}) as run, patch('builtins.print'):
                    primary, secondary = Mock(model='vision'), Mock(model='text')
                    create.side_effect = [primary, secondary]
                    main(argv + flags)
                    args = run.call_args.kwargs
                    primary.close.assert_called_once()
                    if not flags:
                        self.assertEqual(create.call_count, 2)
                        self.assertEqual(create.call_args.kwargs['max_workers'], 2)
                        self.assertEqual(create.call_args.kwargs['api_key'], 'fixture-only')
                        self.assertNotIn('api_key', args['screen_config'])
                        self.assertIs(args['screen_callback'].func, secondary.chat_text)
                        secondary.close.assert_called_once()
                    else:
                        create.assert_called_once()
                        secondary.close.assert_not_called()
                        if flags[0] == '--screen-provider':
                            self.assertEqual(ollama.call_args.kwargs['model'], 'qwen3:8b')
                            self.assertEqual(args['screen_config']['max_workers'], 1)
                            self.assertIs(args['screen_callback'], ollama.return_value.chat_text)
                            ollama.return_value.close.assert_called_once()
                        else:
                            self.assertFalse(args['text_screen'])
                            self.assertIsNone(args['screen_callback'])

    def test_invalid_workers_and_offline_never_create_clients(self):
        with patch('engine.v060.__main__.OpenAICompatClient') as cloud, redirect_stderr(io.StringIO()):
            for args in (['--max-workers', '0'], ['--max-workers', '9'], ['--text-screen']):
                with self.subTest(args=args), self.assertRaises(SystemExit) as caught:
                    main(['--input', 'synthetic', '--review', 'offline', *args])
                self.assertEqual(caught.exception.code, 2)
            cloud.assert_not_called()

    def test_final_export_hash_and_actual_usage_in_job_and_attempt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder, _, _, _, contract = fixture(root, text='例文误字与下句。', notes=False)
            out = root/'out'
            retry = dict(kind='connection_error', status=None)

            def scan(prompt, *, max_output_tokens):
                rows = json.loads(prompt.split('\nDATA=', 1)[1])['blocks']
                row = next(r for r in rows if '误字' in r['text'])
                nominated = dict(id=row['id'], quote='误字', category='typo', reason='形近字', confidence='high')
                return dict(findings=[nominated, dict(nominated, quote='例文')],
                            usage=dict(input_tokens=10, output_tokens=3), elapsed_seconds=2., transport_retries=[retry])

            def observe(prompt, images, *, max_output_tokens):
                self.assertEqual(len(images), 1)
                self.assertLessEqual(max(images[0]['width'], images[0]['height']), 256)
                if '\nDATA=' not in prompt:
                    return dict(literal='本文误字与下句。', elapsed_seconds=.5,
                                usage=dict(input_tokens=5, output_tokens=2))
                self.assertEqual(json.loads(prompt.split('\nDATA=', 1)[1])['quote'], '例文')
                return dict(action='edit', old='例文', new='本文', reason='原图字形', elapsed_seconds=1.,
                            usage=dict(input_tokens=12, output_tokens=4, total_tokens=16))

            with patch.object(runner, 'run_review', wraps=runner.run_review) as review:
                result = runner.run(folder, out, title='试验', contract=contract, make_epub=False,
                    transport_identity=dict(provider='nous'), max_workers=3, text_screen=True, screen_callback=scan,
                    screen_vision_callback=observe, screen_config=dict(provider='ollama', max_workers=1,
                        max_candidates=1, image_max_edge=256, api_key='not persisted'))
            self.assertEqual(review.call_args.kwargs['max_workers'], 3)
            self.assertIn('本文误字', Path(result['outputs']['markdown']).read_text(encoding='utf-8'))
            screen = json.loads(Path(result['artifacts']['text_screen']).read_bytes())
            self.assertEqual(len(screen['screen']['candidates']), 2)
            self.assertEqual(screen['vision']['results'][0]['status'], 'edited')
            plan = json.loads(Path(result['artifacts']['final_plan']).read_bytes())
            edited, = screen['vision']['operations']
            block = next(b for b in plan['blocks'] if b['source_id'] == edited['source_id'])
            self.assertEqual(plan['reviewed_text_hashes'][edited['source_id']], digest(block['text']))
            costs = result['costs']
            self.assertEqual({key: costs[key] for key in ('model_calls', 'local_model_calls', 'external_api_calls',
                'known_tokens', 'failed_calls', 'request_duration_seconds', 'unknown_usage_calls', 'text_screen_calls',
                'text_screen_tokens', 'text_screen_vision_calls', 'text_screen_vision_tokens')},
                dict(model_calls=4, local_model_calls=2, external_api_calls=2, known_tokens=36, failed_calls=1,
                     request_duration_seconds=3.5, unknown_usage_calls=1, text_screen_calls=2,
                     text_screen_tokens=13, text_screen_vision_calls=2, text_screen_vision_tokens=23))
            self.assertEqual(json.loads((out/'attempts/000001.json').read_bytes())['costs'], costs)
            self.assertNotIn('not persisted', (out/'job.json').read_text(encoding='utf-8'))

    def test_missing_crop_and_text_bound_evidence_do_not_count_as_vision_calls(self):
        source = dict(source_id='a', text='疑似错字', role='body', page=0, bbox=[.1,.1,.9,.2])
        vision = Mock()
        finding = dict(source_id='a', quote='错字')
        for protected in ({}, {'within_source_paragraph_breaks': [{'offset': 1}]}, {'note_ref_spans': [{'start': 1}]}):
            result = verify_screen_findings({'pdf': 'missing.pdf'}, {'blocks': [source | protected]}, [finding], vision)
            self.assertFalse(result['operations'])
            self.assertEqual(result['report']['calls'], 0)
            self.assertEqual(result['report']['failed_calls'], 0)
            self.assertEqual(result['results'][0]['status'], 'rejected' if protected else 'failed')
        vision.assert_not_called()

    @patch('engine.nous_bridge.http.client.HTTPSConnection')
    def test_persistent_bridge_keeps_the_legacy_request_user_agent(self, connect):
        conn = connect.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'{}'
        with patch.object(nous_bridge, '_resolver', return_value=Mock(return_value=dict(base_url=nous_bridge.BASE, api_key='fixture'))):
            bridge = nous_bridge._PersistentBridge('fixture')
        try:
            bridge.send(dict(action='chat', timeout=2, body={'model':'fixture'}))
            from urllib.request import build_opener
            self.assertEqual(conn.request.call_args.kwargs['headers']['User-Agent'], dict(build_opener().addheaders)['User-agent'])
        finally:
            bridge.close()

    def test_blind_confirmation_vetoes_an_inconsistent_visual_edit(self):
        from engine.v060.text_screen import _blind_match
        edit = dict(start=4, end=5, old='甲', new='乙')
        self.assertTrue(_blind_match('四字前文甲以及后文。', edit, '四字前文乙以及后文。'))
        self.assertFalse(_blind_match('四字前文甲以及后文。', edit, '四字前文甲以及后文。'))
        self.assertFalse(_blind_match('四字前文甲以及后文。', edit, '甲以及后文。四字前文乙以及后文。四字前文甲以及后文。'))

    @patch('engine.nous_vision.NousVisionClient', autospec=True)
    def test_nous_explicit_none_disables_default_reasoning(self, bridge):
        from engine.v060.cloud_client import OpenAICompatClient
        bridge.return_value._send_once.return_value = dict(choices=[dict(finish_reason='stop', message=dict(content='{}'))])
        with OpenAICompatClient('nous') as client:
            wire = client.chat_text('JSON', reasoning_effort='none')['request']
            self.assertEqual(wire['reasoning_effort'], 'none')
            self.assertNotIn('reasoning', wire)

    def test_suppressed_blank_page_is_not_requeued_after_review_materialization(self):
        import pymupdf
        from engine.v050.document import load_document

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / 'input'
            extracted = folder / 'extracted'
            extracted.mkdir(parents=True)
            with pymupdf.open() as pdf:
                pdf.new_page(width=500, height=700)
                pdf.new_page(width=500, height=700)
                pdf.save(folder / 'original.pdf')
            body_text = '这是足够长的例文正文，' + '后续正常内容。' * 5
            pages = [
                dict(page_idx=0, blocks=[
                    dict(type='paragraph_title', content='第一章', level=1, bbox=[.1, .1, .9, .15]),
                    dict(type='text', content=body_text, bbox=[.1, .2, .9, .5]),
                ]),
                dict(page_idx=1, blocks=[]),
            ]
            (extracted / 'middle_json.json').write_text(json.dumps(dict(pages=pages), ensure_ascii=False), encoding='utf-8')
            (extracted / 'markdown.md').write_text('# 第一章\n\n' + body_text, encoding='utf-8')
            contract = root / 'contract.md'
            contract.write_text('contract', encoding='utf-8')
            doc = load_document(folder)
            seen_pages = []

            def review_callback(prompt, images, *, max_output_tokens):
                req = json.loads(prompt.split('REQUEST=', 1)[1])
                seen_pages.append(req['task']['page'])
                body = next(t for t in req['targets'] if '例文' in t['text'])
                return dict(
                    decisions=[
                        dict(source_id=t['source_id'],
                             status='edit' if t['source_id'] == body['source_id'] else 'no_change',
                             edits=[dict(old='这是足够长的例文正文', new='这是足够长的本文正文')] if t['source_id'] == body['source_id'] else [],
                             structure=None,
                             reason='原图字形')
                        for t in req['targets']
                    ],
                    systemic=None,
                )

            from engine.v060.local import PASSES
            out = root / 'out'
            result = runner.run(
                folder, out, title='空白页回归', contract=contract, make_epub=False,
                visual_detection=True, passes=PASSES,
                callback=review_callback, model='fixture-vision', max_calls=5, max_output_tokens=4096,
                sample_pages=1, transport_identity=dict(provider='nous', supports_full_queue=True),
                image_loader=lambda d, t: [dict(page=p, base64_png='AA==') for p in t['pages']],
            )
            self.assertEqual(seen_pages, [0])
            self.assertFalse(any(p.get('kind') == 'unparsed_page' or p.get('status') == 'new_after_review'
                                 for p in result['pending_review']))
            plan = json.loads(Path(result['artifacts']['final_plan']).read_bytes())
            self.assertEqual([op['page'] for op in plan['operations'] if op.get('op') == 'blank_unparsed_page'], [1])
            self.assertFalse(any(i['kind'] == 'unparsed_page' for i in plan['issues']))
