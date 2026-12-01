"""Offline tests for transports and source-preserving screening."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch
from http.client import RemoteDisconnected

import pymupdf

from engine import nous_bridge
from engine.nous_vision import NousTransportError, NousVisionClient
from engine.v060.cloud_client import CloudTransportError, OllamaTextClient, OpenAICompatClient
from engine.v060.review_config import resolve_review
from engine.v060.text_screen import build_screen_chunks, compute_finding_crop, screen_book_text, verify_screen_findings
from tests.test_phase1_cloud_client import completion


def wire(data, status=200):
    response = MagicMock(status=status, headers={})
    response.__enter__.return_value = response
    response.read.return_value = json.dumps(data).encode()
    response.getheader.return_value = None
    return response


class TransportTests(unittest.TestCase):
    @patch('engine.v060.cloud_client.http.client.HTTPSConnection')
    def test_direct_http_reuses_connection_and_never_follows_redirect(self, factory):
        conn = factory.return_value
        conn.getresponse.side_effect = [wire(completion()), wire(completion()), wire({}, 302)]
        with OpenAICompatClient('openai_compat', base_url='https://example.invalid/v1', api_key='fixture') as client:
            client.chat_text('JSON')
            client.chat_text('JSON')
            with self.assertRaises(CloudTransportError) as caught:
                client.chat_text('JSON')
            self.assertEqual(caught.exception.status, 302)
        factory.assert_called_once()
        self.assertEqual(conn.request.call_count, 3)
        self.assertEqual(conn.request.call_args.args, ('POST', '/v1/chat/completions'))
        conn.close.assert_called()

    @patch('engine.v060.cloud_client.time.sleep')
    @patch('engine.v060.cloud_client.http.client.HTTPSConnection')
    def test_direct_http_replaces_bad_connections_with_bounded_retry(self, factory, sleep):
        connections = [Mock(getresponse=Mock(side_effect=RemoteDisconnected())) for _ in range(2)]
        connections.append(Mock(getresponse=Mock(return_value=wire(completion()))))
        factory.side_effect = connections
        with OpenAICompatClient('openai_compat', base_url='https://example.invalid', api_key='fixture') as client:
            result = client.chat_text('JSON')
        self.assertEqual(factory.call_count, 3)
        self.assertEqual(len(result['transport_retries']), 2)
        self.assertEqual(len(sleep.call_args_list), 2)
        self.assertGreater(sleep.call_args_list[1].args[0], sleep.call_args_list[0].args[0])
        for conn in connections:
            conn.close.assert_called()

    @patch('engine.v060.cloud_client.http.client.HTTPConnection')
    def test_ollama_local_wire_and_usage(self, factory):
        conn = factory.return_value
        conn.getresponse.return_value = wire(dict(model='qwen3:8b', done=True, done_reason='stop',
            message=dict(content='{"findings":[]}'), prompt_eval_count=18, eval_count=6))
        client = OllamaTextClient()
        self.addCleanup(client.close)
        result = client.chat_text('筛查 JSON', max_output_tokens=22)
        self.assertEqual(result['parsed'], {'findings': []})
        self.assertEqual(result['usage']['total_tokens'], 24)
        self.assertEqual(conn.request.call_args.args, ('POST', '/api/chat'))
        self.assertNotIn('Authorization', conn.request.call_args.kwargs['headers'])
        self.assertEqual(result['request']['options'], dict(temperature=0, num_ctx=8192, num_predict=22))
        self.assertEqual(result['request']['format'], 'json')
        self.assertIs(result['request']['think'], False)
        for endpoint in ('https://example.invalid', 'http://127.0.0.1:11434?x=1'):
            with self.assertRaises(ValueError):
                OllamaTextClient(endpoint)

    @patch('engine.nous_bridge.http.client.HTTPSConnection')
    @patch('engine.nous_bridge._resolver')
    def test_bridge_line_protocol_reconnect_refresh_and_shutdown(self, resolver, factory):
        resolver.return_value.side_effect = [dict(base_url=nous_bridge.BASE, api_key=key)
                                             for key in ('old-fixture-key', 'new-fixture-key')]
        first, second, third = MagicMock(), MagicMock(), MagicMock()
        factory.side_effect = [first, second, third]
        first.getresponse.side_effect = [wire({'ok': 1}), RemoteDisconnected()]
        second.getresponse.return_value = wire({}, 401)
        third.getresponse.side_effect = [wire({'ok': 2}), wire({'ok': 3})]
        req = json.dumps(dict(action='chat', timeout=1, hermes_root='fixture', body={'text': '原文'}))
        stdout = io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO('\n'.join([req]*3 + ['{"action":"shutdown"}', req]))), \
                patch.object(sys, 'stdout', stdout):
            nous_bridge.persistent_main()
        self.assertEqual([json.loads(line) for line in stdout.getvalue().splitlines()], [{'ok': 1}, {'ok': 2}, {'ok': 3}])
        resolver.assert_called_once_with('fixture')
        self.assertEqual(resolver.return_value.call_count, 2)
        self.assertTrue(resolver.return_value.call_args.kwargs['force_refresh'])
        self.assertEqual(third.request.call_args.kwargs['headers']['Authorization'], 'Bearer new-fixture-key')
        for conn in (first, second, third):
            conn.close.assert_called()

    def test_lazy_bridge_process_reuse_replacement_and_cleanup(self):
        client = NousVisionClient(max_workers=1)
        self.addCleanup(client.close)
        script = ('import json,os,sys\nfor line in sys.stdin:\n'
                  ' data=json.loads(line); action=data["action"]\n'
                  ' if action=="exit": sys.exit(0)\n'
                  ' print(json.dumps({"pid":os.getpid(),"body":data["body"]}),flush=True)\n')
        with patch.object(client, '_command', return_value=([sys.executable, '-B', '-c', script], os.environ.copy())) as cmd:
            self.assertFalse(client._workers)
            first = client._send_once('chat', {'text': '示例'})
            self.assertEqual(client._send_once('chat')['pid'], first['pid'])
            with self.assertRaises(NousTransportError):
                client._send_once('exit')
            self.assertNotEqual(client._send_once('chat')['pid'], first['pid'])
            self.assertEqual(cmd.call_count, 2)
        proc = next(iter(client._workers)).process
        client.close()
        self.assertIsNotNone(proc.poll())


def block(sid, text, *, page=0, order=0, **fields):
    return dict(dict(source_id=sid, text=text, page=page, order=order, kind='text', role='body',
                     bbox=[.1,.1,.9,.8]), **fields)


class ScreeningTests(unittest.TestCase):
    def test_chunk_boundaries_filtering_and_deterministic_cap(self):
        blocks = [block('head', '章一', role='heading'), block('a', '甲乙正文字', order=1),
                  block('table', '<TABLE>保留</TABLE>', order=2), block('short', 'page 33', order=3),
                  block('toc', '目录标题', order=4, role='toc'), block('hidden', '省略正文', omitted=True, order=5),
                  block('head2', '章二', page=1, role='heading'), block('b', '丙丁重复重复', page=1, order=1)]
        blocks.extend(block(f'index{i}', f'词条{i}（释义），23', page=2, order=i) for i in range(4))
        prepared = dict(blocks=blocks[::-1])
        chunks = build_screen_chunks({}, prepared)
        self.assertEqual([(c['chapter_title'], [b['source_id'] for b in c['blocks']]) for c in chunks],
                         [('章一', ['a']), ('章二', ['b'])])

        def scan(prompt, *, max_output_tokens):
            chapter = json.loads(prompt.split('\nDATA=')[1])['chapter_title']
            def item(quote, confidence='high', number=0):
                return dict(id=number, quote=quote, category='typo', confidence=confidence, reason='疑似错字')
            findings = ([item('甲乙', 'medium'), item('甲乙', 'medium')] if chapter == '章一'
                        else [item('丙丁'), item('重复'), item('丙丁', number=True), item('不存在')])
            return dict(parsed=dict(findings=findings), model='mock', usage=dict(input_tokens=10, output_tokens=3, total_tokens=13))
        result = screen_book_text({}, prepared, scan, max_workers=2, max_candidates=1)
        self.assertEqual([f['quote'] for f in result['findings']], ['丙丁'])
        self.assertEqual(result['report']['usage']['total_tokens'], 26)
        self.assertEqual(result['report']['raw_findings_count'], 6)

    def test_min_confidence_same_chapter_dedup_and_stratified_cap(self):
        blocks = [
            block('h1', '章一', page=0, role='heading'),
            block('p0', '首先说秘座第一句。', page=0, order=1),
            block('p1', '其次说秘座！第二句，以及普通疑词甲。', page=1, order=1),
            block('p2', '再提秘座，第三句。', page=2, order=1),
            block('p3', '不同称谓张叁和另一处张山。', page=3, order=1),
            block('h2', '章二', page=4, role='heading'),
            block('p4', '第二章也说秘座，应该重新保留。', page=4, order=1),
            block('p5', '第五页末尾错词乙。', page=5, order=1),
            block('p6', '第六页末尾错词丙。', page=6, order=1),
        ]
        prepared = dict(blocks=blocks)
        answers_by_text = {
            '首先说秘座第一句。': [dict(quote='秘座第一', category='typo', confidence='high', reason='称谓“秘座”疑为“秘书”')],
            '其次说秘座！第二句，以及普通疑词甲。': [
                dict(quote='秘座！第二', category='typo', confidence='high', reason='“秘座”疑为“秘书”'),
                dict(quote='普通疑词甲', category='typo', confidence='medium', reason='“疑词”存疑'),
            ],
            '再提秘座，第三句。': [dict(quote='再提秘座，', category='typo', confidence='high', reason='“秘座”疑为“秘书”')],
            '不同称谓张叁和另一处张山。': [
                dict(quote='张叁', category='name_inconsistency', confidence='high', reason='同章作“张三”'),
                dict(quote='张山', category='name_inconsistency', confidence='high', reason='同章作“张三”'),
            ],
            '第二章也说秘座，应该重新保留。': [dict(quote='说秘座，应该', category='typo', confidence='high', reason='“秘座”疑为“秘书”')],
            '第五页末尾错词乙。': [dict(quote='错词乙', category='typo', confidence='high', reason='“错词乙”误识')],
            '第六页末尾错词丙。': [dict(quote='错词丙', category='typo', confidence='high', reason='“错词丙”误识')],
        }

        def scan(prompt, *, max_output_tokens):
            rows = json.loads(prompt.split('\nDATA=')[1])['blocks']
            items = []
            for r in rows:
                for it in answers_by_text.get(r['text'], ()):
                    items.append(dict(id=r['id'], **it))
            return dict(parsed=dict(findings=items), model='mock', usage=dict(input_tokens=5, output_tokens=2))

        high_only = screen_book_text({}, prepared, scan, max_workers=2)
        self.assertEqual([f['quote'] for f in high_only['findings']],
                         ['秘座第一', '张叁', '张山', '说秘座，应该', '错词乙', '错词丙'])
        self.assertEqual(high_only['report']['high_candidate_count'], 8)
        self.assertEqual(high_only['report']['medium_candidate_count'], 1)
        self.assertEqual(high_only['report']['deduplicated_count'], 2)
        self.assertEqual(high_only['report']['truncated_count'], 0)

        with_medium = screen_book_text({}, prepared, scan, max_workers=2, min_confidence='medium', max_candidates=0)
        self.assertIn('普通疑词甲', [f['quote'] for f in with_medium['findings']])
        self.assertIsNone(with_medium['report']['max_candidates'])

        capped = screen_book_text({}, prepared, scan, max_workers=2, max_candidates=2)
        self.assertEqual([f['quote'] for f in capped['findings']], ['秘座第一', '错词丙'])
        self.assertEqual(capped['report']['truncated_count'], 4)
        with self.assertRaises(ValueError):
            screen_book_text({}, prepared, scan, max_candidates=-1)
        with self.assertRaises(ValueError):
            screen_book_text({}, prepared, scan, min_confidence='low')

    def test_original_png_and_visual_gate(self):
        text = '上文错甲再张乙与[^脚注]及下文'
        source = block('s', text)
        self.assertLess(compute_finding_crop(source, '错甲')[3]-compute_finding_crop(source, '错甲')[1], .25)
        prepared = dict(blocks=[source])
        cases = [('错甲', '错甲', '正甲'), ('甲再', '甲再', '甲又'), ('张乙', '张乙', '章乙'),
                 ('脚注', '脚注', '注释'), ('与[', '与', '与\n'), ('下文', '上文', '前文')]
        answers = {quote: (old, new) for quote, old, new in cases}

        def observe(prompt, images, *, max_output_tokens):
            quote = json.loads(prompt.split('\nDATA=')[1])['quote']
            image, = images
            self.assertLessEqual(max(image['width'], image['height']), 256)
            old, new = answers[quote]
            return dict(parsed=dict(action='edit', old=old, new=new, reason='按图核验'),
                        usage=dict(input_tokens=2, output_tokens=1, total_tokens=3))

        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((90, 170), 'Synthetic original page')
            result = verify_screen_findings(dict(pdf=pdf.tobytes()), prepared,
                        [dict(source_id='s', quote=q) for q, _, _ in cases], observe, image_max_edge=256)
        self.assertEqual(result['blocks'][0]['text'], '上文正甲再章乙与[^脚注]及下文')
        self.assertEqual(source['text'], text)
        self.assertEqual([r['status'] for r in result['results']], ['edited', 'rejected', 'edited', 'rejected', 'rejected', 'rejected'])
        self.assertEqual(result['report']['usage']['total_tokens'], 18)


class ConfigTests(unittest.TestCase):
    def test_defaults_and_gate(self):
        local = dict(model='vision', endpoint='http://127.0.0.1:11434', num_ctx=8192, timeout=30)
        config = dict(provider='ollama', ollama=local,
                      local_budget=dict(max_calls=1, output_token_budget=1024, per_call_output_tokens=512))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            def resolve(**extra):
                path.write_text(json.dumps(dict(config, **extra)), encoding='utf-8')
                return resolve_review(path)
            defaults = resolve()
            self.assertEqual(defaults['max_workers'], 1)
            self.assertEqual(defaults['text_screen']['model'], 'qwen3:8b')
            self.assertFalse(defaults['text_screen']['enabled'])
            with self.assertRaisesRegex(ValueError, 'external.enabled'):
                resolve(text_screen=dict(enabled=True, provider='nous'))
            got = resolve(external=dict(enabled=True), text_screen=dict(enabled=True, provider='nous'))
            self.assertEqual(got['text_screen']['model'], 'openai/gpt-6-luna')
            self.assertEqual(got['text_screen']['max_candidates'], 200)
            self.assertEqual(got['text_screen']['min_confidence'], 'high')
            unlimited = resolve(external=dict(enabled=True),
                                text_screen=dict(enabled=True, provider='nous', max_candidates=None, min_confidence='medium'))
            self.assertIsNone(unlimited['text_screen']['max_candidates'])
            self.assertEqual(unlimited['text_screen']['min_confidence'], 'medium')
            zero_override = resolve_review(path, screen_max_candidates=0)
            self.assertIsNone(zero_override['text_screen']['max_candidates'])
            for bad in (dict(max_candidates=-1), dict(max_candidates=1001), dict(max_candidates=True), dict(min_confidence='low')):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    resolve(external=dict(enabled=True), text_screen=dict(enabled=True, provider='nous', **bad))
            self.assertFalse(resolve_review(path, review='offline')['text_screen']['enabled'])
