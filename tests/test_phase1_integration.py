"""Phase 1 wiring tests; no real model requests or private fixtures."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from engine.v050.document import digest, load_document, save_json
from engine.v060 import local_protocol, runner
from engine.v060.__main__ import main
from engine.v060.export import export_book, render_book
from engine.v060.local import prepare, resolve_high_confidence_boundaries
from engine.v060.toc_planner import apply_toc_plan
from tests.test_v060_layout import fixture


def read_json(path):
    return json.loads(Path(path).read_bytes())


class Phase1IntegrationTests(unittest.TestCase):
    def test_cli_wires_both_cloud_providers_and_opt_outs(self):
        for provider, extra in [('nous', []), ('openai_compat', ['--no-global-toc']),
                                ('openai_compat', ['--no-punctuation-normalize']),
                                ('nous', ['--resume-implementation-update'])]:
            with self.subTest(provider=provider, extra=extra), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                options = dict(enabled=True, model='test-vision', text_model='test-text', reasoning_effort='medium',
                               timeout=91, image_max_edge=900, use_compact_protocol=False,
                               max_calls=3, output_token_budget=1024, per_call_output_tokens=512)
                section = 'external' if provider == 'nous' else provider
                if provider == 'openai_compat':
                    options.update(base_url='https://example.invalid/v1', api_key_env='FAKE_TEST_KEY')
                else:
                    options.update(hermes_root='test-hermes-root', hermes_python='test-hermes-python')
                config = root / 'config.json'
                save_json(config, dict(provider=provider, global_toc=True, **{section: options}))
                with patch('engine.v060.__main__.OpenAICompatClient') as client, patch('engine.v060.__main__.CloudReviewAdapter') as adapter, patch('engine.v060.__main__.run', return_value={'status': 'complete'}) as run, patch('builtins.print'):
                    main(['--input', str(root/'input'), '--outdir', str(root/'out'),
                          '--review', provider, '--review-config', str(config), *extra])
                self.assertEqual(client.call_args.kwargs['provider'], provider)
                for name in ('model', 'text_model', 'reasoning_effort', 'timeout', 'base_url', 'api_key_env',
                             'hermes_root', 'hermes_python'):
                    self.assertEqual(client.call_args.kwargs[name], options.get(name))
                adapter.assert_called_once_with(client.return_value, use_compact_protocol=False, image_max_edge=900)
                args = run.call_args.kwargs
                self.assertIs(args['callback'], adapter.return_value)
                self.assertIs(args['transport_identity'], adapter.return_value.transport_identity.return_value)
                self.assertEqual(args['image_loader'].keywords, {'max_edge': 900})
                toc = not {'--no-global-toc', '--resume-implementation-update'}.intersection(extra)
                self.assertEqual(args['global_toc'], toc)
                self.assertIs(args['toc_callback'], client.return_value.chat_text if toc else None)
                self.assertEqual(args['normalize_punctuation'], '--no-punctuation-normalize' not in extra)

    def test_real_toc_plan_survives_review_and_costs_are_not_double_counted_on_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, _, _, _, contract = fixture(root)
            middle_path = folder / 'extracted' / 'middle_json.json'
            pages = json.loads(middle_path.read_text(encoding='utf-8'))
            pages['pages'][0]['blocks'].insert(0, dict(type='paragraph_title', content='总纲', level=1, bbox=[.1, .02, .9, .08]))
            middle_path.write_text(json.dumps(pages, ensure_ascii=False), encoding='utf-8')
            doc = load_document(folder)
            heading = next(b['source_id'] for b in doc['blocks'] if b['text'] == '章节')
            def plan(prompt, **kwargs):
                self.assertEqual(kwargs, dict(max_output_tokens=8192, json_mode=True))
                ctx = json.loads(prompt.split('\nBOOK=', 1)[1])
                cid = next(c['id'] for c in ctx['candidates'] if c['text'] == '章节')
                return dict(raw=json.dumps(dict(set_heading=[dict(id=cid, level=2, reason='分节')])),
                            usage=dict(input_tokens=40, output_tokens=8), elapsed_seconds=.25)
            toc = Mock(side_effect=plan)
            real_review = runner.run_review
            def review(document, prepared, directory, **kwargs):
                self.assertTrue(kwargs['local_queue'])
                self.assertTrue(kwargs['defer_contents'])
                result = real_review(document, prepared, directory, **kwargs)
                # An independent visual operation forces the final recomputation.
                result['operations'].append(dict(kind='review_structure', origin='model',
                    source_id=doc['blocks'][-1]['source_id'], field='join_previous', new=False))
                return result
            with patch.object(runner, 'run_review', side_effect=review):
                for new_calls in (1, 0):
                    result = runner.run(folder, root/'out', title='测试', contract=contract, make_epub=False,
                        toc_callback=toc, global_toc=True,
                        transport_identity=dict(provider='openai_compat', supports_full_queue=True))
                    final = read_json(result['artifacts']['final_plan'])
                    self.assertEqual(next(b['level'] for b in final['blocks'] if b['source_id'] == heading), 2)
                    self.assertEqual(read_json(result['artifacts']['toc_plan'])['overrides'][heading]['level'], 2)
                    costs = result['costs']
                    self.assertEqual((costs['model_calls'], costs['external_api_calls'], costs['global_toc_calls']), (1, 1, 1))
                    self.assertEqual((costs['new_model_calls'], costs['new_global_toc_calls']), (new_calls, new_calls))
                    self.assertEqual((costs['known_tokens'], costs['global_toc_tokens'], costs['request_duration_seconds']), (48, 48, .25))
            toc.assert_called_once()
            changed = runner._after_review(doc, (), dict(blocks=doc['blocks'], operations=[
                dict(kind='review_structure', source_id=heading, field='level', new=1)]),
                base_structure_overrides={heading: dict(role='heading', level=2)})
            self.assertEqual(next(b['level'] for b in changed['blocks'] if b['source_id'] == heading), 1)

    def test_corrupt_review_ledger_does_not_mask_primary_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, _, _, _, contract = fixture(root)
            def fail(document, prepared, directory, **kwargs):
                attempts = directory / 'attempts'
                attempts.mkdir(parents=True)
                (attempts/'000001.json').write_text('{bad json', encoding='utf-8')
                save_json(attempts/'000002.json', [])
                raise RuntimeError('primary failure')
            with patch.object(runner, 'run_review', side_effect=fail), self.assertRaisesRegex(RuntimeError, 'primary failure'):
                runner.run(folder, root/'out', title='测试', contract=contract, make_epub=False)
            record = read_json(root/'out/attempts/000001.json')
            self.assertEqual(record['status'], 'failed')
            self.assertEqual(record['error'], 'RuntimeError: primary failure')
            self.assertEqual(len(record['review_ledger_errors']), 2)
            self.assertEqual(record['costs']['unknown_usage_calls'], 2)

    def test_punctuation_rebases_heading_and_keeps_reciprocal_notes_in_epub(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, doc, _, _, _ = fixture(root, text='中文, 正文①，接着: 另一个问题?②')
            doc['blocks'][0]['text'] = '标题: 甲, 乙 & 丙'
            prepared = prepare(doc)
            old_md, old_nav, _ = render_book(doc, prepared)
            self.assertIn('标题\\: 甲, 乙 &amp; 丙', old_md)
            self.assertEqual(old_nav[0]['text'], '标题: 甲, 乙 & 丙')
            result = export_book(doc, prepared, root/'out', title='测试', normalize_punctuation=True)
            self.assertTrue(all(check['passed'] for check in result['checks'].values()))
            self.assertEqual(set(result['checks']), {'package', 'content', 'navigation'})
            self.assertEqual(result['note_count'], 2)
            md = Path(result['markdown']).read_text(encoding='utf-8')
            self.assertIn('# 标题：甲，乙 &amp; 丙', md)
            self.assertEqual(read_json(root/'out/navigation.json')[0]['text'], '标题：甲，乙 & 丙')
            ledger = read_json(result['sources'])
            self.assertGreaterEqual(result['punctuation_stats']['punctuation_changes'], 5)
            self.assertEqual(ledger['punctuation_stats'], result['punctuation_stats'])
            for row in ledger['blocks']:
                if 'span' in row:
                    self.assertEqual(digest(md[slice(*row['span'])]), row['rendered_sha256'])

    def test_compact_protocol_rejects_duplicate_top_level_and_nested_keys(self):
        inverse = local_protocol.SourceMap({0: 'target'})
        valid = '{"checked":[0],"decisions":[],"systemic":null,"source_layouts":[],"source_additions":[]}'
        self.assertEqual(json.loads(local_protocol.decode(valid, inverse))['decisions'][0]['source_id'], 'target')
        for invalid in (valid.replace('"checked":[0]', '"checked":[],"checked":[0]'),
                        valid.replace('"systemic":null', '"systemic":{"reason":1,"reason":2}')):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'duplicate|Duplicate'):
                local_protocol.decode(invalid, inverse)

    def test_toc_demotion_preserves_independent_inset_title_evidence(self):
        rows = [dict(source_id=sid, page=0, order=idx, kind='paragraph_title' if role=='heading' else 'text',
                     role=role, text=text, bbox=box, level=1 if role=='heading' else None)
                for idx, (sid, role, text, box) in enumerate((
                    ('parent', 'heading', '宣传页书名', [.2,.1,.8,.15]),
                    ('intro', 'body', '书中引用了《山间日记》，其中写道：', [.1,.3,.9,.4]),
                    ('title', 'heading', '山间日记（选段）', [.3,.43,.7,.46]),
                    ('excerpt', 'body', '……引文内容……', [.1,.48,.9,.54])))]
        context = dict(candidates=[0, 1], source_ids={0: 'parent', 1: 'title'}, dropped_candidate_count=0)
        issue = dict(kind='embedded_heading', page=0, source_ids=['intro', 'title'], issue_id='test-inset')
        direct_plan = dict(demote_to_body=[dict(id=0, reason='非章节书名'), dict(id=1, reason='引文题名，不是章节')])
        subtitle_plan = dict(demote_to_body=[dict(id=0, reason='非章节书名')],
                             demote_to_subtitle=[dict(id=1, parent_id=0, reason='引文题名，不是章节')])
        for name, plan in (('direct', direct_plan), ('parent_demoted_subtitle', subtitle_plan)):
            with self.subTest(plan=name):
                result = apply_toc_plan(dict(blocks=rows, issues=[issue]), context, plan)
                self.assertEqual(result['report']['status'], 'completed')
                self.assertEqual(result['overrides']['title'], dict(role='inset_title', level=None))
                self.assertEqual(result['resolved_issue_ids'], ['test-inset'])
                change = next(c for c in result['report']['changes'] if c['source_id'] == 'title')
                self.assertIn('printed_heading_evidence', change)
                doc = dict(blocks=[dict(r) for r in rows], input_digest='fixed', page_count=1,
                           assets_root='.', input_hashes={'assets': {}})
                replayed = prepare(doc, structure_overrides=result['overrides'])
                md, nav, _ = render_book(doc, replayed)
                self.assertIn('**山间日记（选段）**', md)
                self.assertEqual(nav, [])
        rows[3]['text'] = '普通段落，没有引文标记。'
        for name, plan in (('direct_no_evidence', direct_plan), ('subtitle_no_evidence', subtitle_plan)):
            with self.subTest(plan=name):
                result = apply_toc_plan(dict(blocks=rows, issues=[issue]), context, plan)
                self.assertEqual(result['overrides']['title'], dict(role='body', level=None))

    def test_short_comma_line_needs_strong_printed_indent_to_compress(self):
        geometry = dict(reference_lines=5, margin_left=.14, margin_right=.84, glyph_height=24,
                        last_shortfall=10, first_indent=2.1, indented_starts=3)
        for indent, short, expected in [(2.1, 10, True), (0, 10, False), (2.1, 4, False)]:
            with self.subTest(indent=indent, short=short):
                left = dict(source_id='before', role='body', page=0, text='这是明晰的一段文字，')
                right = dict(source_id='after', role='body', page=1, text='下一段从缩进开始。', join_previous=True)
                proof = dict(previous=dict(geometry, last_shortfall=short), following=dict(geometry, first_indent=indent))
                issue = dict(kind='paragraph_boundary', issue_id='seam', source_ids=['before','after'], printed_boundary=proof)
                prepared = dict(blocks=[left,right], issues=[issue], operations=[])
                resolve_high_confidence_boundaries(prepared, {})
                self.assertEqual(not prepared['issues'], expected)
                self.assertEqual(right['join_previous'], not expected)
